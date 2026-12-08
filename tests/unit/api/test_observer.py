"""L0 observer registry and runtime identity (ZCP-142)."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from zeus_client.api.observer import Observer
from zeus_client.config.models import ClientSettings, RuntimeConfig
from zeus_client.domain.messages import TurnStatus
from zeus_client.observability.logging import CaptureLogHandler, get_family_logger
from zeus_client.ports import LlmRequest, LlmResponse, VerbHopResult, VerbRequest
from zeus_client.runtime import ZeusRuntime


class _DirectLlm:
    async def complete(self, req: LlmRequest) -> LlmResponse:
        return LlmResponse(content="hi", tool_calls=())


class _RecordingZeus:
    def __init__(self) -> None:
        self.reqs: list[VerbRequest] = []

    async def call_verb(self, req: VerbRequest) -> VerbHopResult:
        self.reqs.append(req)
        return VerbHopResult(ok=True, status_code=200, req_id="req-direct", body={"ok": True})


@pytest.mark.asyncio
async def test_on_and_on_any_are_idempotent_and_detach_copies() -> None:
    obs = Observer()
    seen: list[tuple[str, int]] = []
    specific_calls: list[str] = []

    def specific(event: str, data: dict[str, Any]) -> dict[str, int]:
        specific_calls.append(event)
        data["n"] = 2
        return {"n": 9}

    def any_handler(event: str, data: dict[str, Any]) -> None:
        seen.append((event, data["n"]))

    obs.on("run_start", specific)
    obs.on("run_start", specific)
    obs.on_any(any_handler)
    obs.on_any(any_handler)

    src = {"n": 1}
    await obs.observe("run_start", src)
    await obs.observe("final_answer", {"n": 4})

    assert src["n"] == 1
    assert specific_calls == ["run_start"]
    # any_handler ran once per event and did not see the mutation or the return value
    assert seen == [("run_start", 1), ("final_answer", 4)]


@pytest.mark.asyncio
async def test_async_handler_is_awaited_and_raise_logs_080001() -> None:
    obs = Observer()
    seen: list[str] = []

    async def async_ok(event: str, data: dict[str, Any]) -> str:
        seen.append(event)
        return "ignored"

    def boom(event: str, data: dict[str, Any]) -> None:
        raise RuntimeError("observer blew up")

    obs.on("ai_response", boom)
    obs.on("ai_response", async_ok)
    obs.on("ai_response", boom)

    sink: list[dict[str, Any]] = []
    logger = logging.getLogger("zeus_client")
    handler = CaptureLogHandler(sink)
    logger.addHandler(handler)
    get_family_logger().set_level("info")
    try:
        await obs.observe("ai_response", {"round": 1})
    finally:
        logger.removeHandler(handler)

    assert seen == ["ai_response"]
    errors = [row for row in sink if row["attrs"].get("error.code") == "080001"]
    assert len(errors) == 1
    assert errors[0]["level"] == "ERROR"
    assert errors[0]["attrs"]["error.message"] == "observer handler panic/error"


@pytest.mark.asyncio
async def test_runtime_observer_identity_and_run_turn() -> None:
    llm = _DirectLlm()
    cfg = RuntimeConfig(settings=ClientSettings(durable_sessions=False, ai_process_result=False))
    rt = ZeusRuntime(cfg, llm=llm)
    first = rt.observer
    second = rt.observer
    assert first is second
    seen: list[str] = []
    first.on("final_answer", lambda event, data: seen.append(str(data.get("answer"))))
    result = await rt.agent.run_turn(
        "hello",
        chat_request={"messages": [{"role": "system", "content": "sys"}]},
    )
    assert result.status is TurnStatus.OK
    assert seen == [result.answer]
    assert rt.observer is first


@pytest.mark.asyncio
async def test_direct_zeus_call_does_not_emit_observer_events() -> None:
    zeus = _RecordingZeus()
    rt = ZeusRuntime(RuntimeConfig(), zeus=zeus)
    seen: list[str] = []
    rt.observer.on_any(lambda event, data: seen.append(event))
    result = await rt.data.find({"entity_type": "Beer"})
    assert result.ok is True
    assert zeus.reqs
    assert seen == []
