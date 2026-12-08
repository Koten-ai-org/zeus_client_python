"""Read-only L0 observer events on the agent turn (ZCP-142)."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from tests.unit.application.test_agent_turn import (
    FIND_TOOL,
    RETURN_TOOL,
    ScriptedLlm,
    ScriptedZeus,
    _return_args,
    _tc,
)

from zeus_client.api.observer import Observer
from zeus_client.application.agent_turn import AgentTurnUseCase, run_agent_turn
from zeus_client.application.middleware import MiddlewareChain, MiddlewareContext, NoopMiddleware
from zeus_client.config.models import ClientSettings
from zeus_client.domain.errors import ErrorCode, LlmError, ZeusToolError
from zeus_client.domain.messages import TurnRequest, TurnStatus
from zeus_client.domain.session import SessionHandle
from zeus_client.observability.logging import CaptureLogHandler, get_family_logger
from zeus_client.ports import LlmResponse, VerbHopResult

NINE = (
    "run_start",
    "contract_status",
    "round_start",
    "ai_response",
    "tool_call_planned",
    "zeus_result",
    "round_end",
    "final_answer",
    "policy_decision",
)


def _first_seen(names: list[str]) -> list[str]:
    out: list[str] = []
    for name in names:
        if name not in out:
            out.append(name)
    return out


def _octets(body: dict[str, Any]) -> int:
    return len(json.dumps(body).encode("utf-8"))


@pytest.mark.asyncio
async def test_find_then_return_emits_nine_names_in_order() -> None:
    find_body = {"result": {"items": [{"name": "IPA"}]}}
    llm = ScriptedLlm(
        script=[
            LlmResponse(
                content=None,
                tool_calls=(
                    _tc("find", {"entity_type": "Beer", "limit": 2}, "c1"),
                    _tc("return", _return_args(), "c2"),
                ),
                usage={"prompt_tokens": 11, "completion_tokens": 7},
            )
        ]
    )
    zeus = ScriptedZeus(
        results={
            "find": VerbHopResult(
                ok=True,
                status_code=200,
                req_id="req-find-1",
                body=find_body,
            )
        }
    )
    events: list[tuple[str, dict[str, Any]]] = []

    async def collect(event: str, data: dict[str, Any]) -> None:
        events.append((event, json.loads(json.dumps(data))))

    obs = Observer()
    obs.on_any(collect)
    result = await run_agent_turn(
        TurnRequest(
            message="list beers",
            tools=(FIND_TOOL, RETURN_TOOL),
            settings=ClientSettings(ai_process_result=False, max_rounds=4),
        ),
        llm=llm,
        zeus=zeus,
        observer=obs,
    )
    names = [event for event, _ in events]
    assert result.status is TurnStatus.OK
    assert _first_seen(names) == list(NINE)
    assert set(names) == set(NINE)
    assert names == [
        "run_start",
        "contract_status",
        "round_start",
        "ai_response",
        "tool_call_planned",
        "zeus_result",
        "zeus_result",
        "round_end",
        "final_answer",
        "policy_decision",
    ]

    contract = next(data for event, data in events if event == "contract_status")
    assert contract["status"] == "none"
    assert contract["contract_id"] == ""

    ai = next(data for event, data in events if event == "ai_response")
    assert ai["tokens.input"] == 11
    assert ai["tokens.output"] == 7
    assert "raw" not in ai
    assert "content" not in ai

    planned = next(data for event, data in events if event == "tool_call_planned")
    assert planned["name"] == "find"
    assert planned["args"] == {"entity_type": "Beer", "limit": 2}

    zeus_rows = [data for event, data in events if event == "zeus_result"]
    find = next(row for row in zeus_rows if row["name"] == "find")
    assert find["req_id"] == "req-find-1"
    assert find["status"] == 200
    assert isinstance(find["duration_ms"], int) and find["duration_ms"] >= 0
    assert find["bytes.in"] == _octets(dict(zeus.calls[0].body))
    assert find["bytes.out"] == _octets(find_body)
    assert "memory.heap_bytes" not in find

    decision = next(data for event, data in events if event == "policy_decision")
    assert decision["policy"] == "answer"
    assert isinstance(decision["flags"], dict)


@pytest.mark.asyncio
async def test_direct_answer_omits_tool_events_and_tokens_without_usage() -> None:
    events: list[str] = []
    payloads: list[dict[str, Any]] = []

    def collect(event: str, data: dict[str, Any]) -> None:
        events.append(event)
        if event == "ai_response":
            payloads.append(dict(data))

    obs = Observer()
    obs.on_any(collect)
    result = await run_agent_turn(
        TurnRequest(message="hi", tools=()),
        llm=ScriptedLlm(script=[LlmResponse(content="Hello from Zeus.", tool_calls=())]),
        zeus=None,
        observer=obs,
    )
    assert result.status is TurnStatus.OK
    assert events == [
        "run_start",
        "contract_status",
        "round_start",
        "ai_response",
        "round_end",
        "final_answer",
    ]
    assert "tool_call_planned" not in events
    assert "zeus_result" not in events
    assert "policy_decision" not in events
    assert "tokens.input" not in payloads[0]
    assert "tokens.output" not in payloads[0]


@pytest.mark.asyncio
async def test_sessions_on_reports_handle_contract_status() -> None:
    events: list[dict[str, Any]] = []

    def collect(event: str, data: dict[str, Any]) -> None:
        if event == "contract_status":
            events.append(dict(data))

    obs = Observer()
    obs.on("contract_status", collect)
    session = SessionHandle(
        session_id="sess-1",
        round=2,
        contract_id="ctr-9",
        contract_status="bound",
    )
    await run_agent_turn(
        TurnRequest(
            message="hi",
            enable_sessions=True,
            session=session,
        ),
        llm=ScriptedLlm(script=[LlmResponse(content="ok", tool_calls=())]),
        observer=obs,
    )
    assert events == [{"contract_id": "ctr-9", "status": "bound"}]

    events.clear()
    await run_agent_turn(
        TurnRequest(message="hi", enable_sessions=False, session=session),
        llm=ScriptedLlm(script=[LlmResponse(content="ok", tool_calls=())]),
        observer=obs,
    )
    assert events == [{"contract_id": "", "status": "none"}]


@pytest.mark.asyncio
async def test_raising_handler_keeps_turn_ok_and_logs_080001() -> None:
    def boom(event: str, data: dict[str, Any]) -> None:
        raise RuntimeError("observer blew up")

    obs = Observer()
    obs.on("run_start", boom)
    sink: list[dict[str, Any]] = []
    logger = logging.getLogger("zeus_client")
    handler = CaptureLogHandler(sink)
    logger.addHandler(handler)
    get_family_logger().set_level("info")
    try:
        result = await run_agent_turn(
            TurnRequest(message="hi"),
            llm=ScriptedLlm(script=[LlmResponse(content="Hello from Zeus.", tool_calls=())]),
            observer=obs,
        )
    finally:
        logger.removeHandler(handler)
    assert result.status is TurnStatus.OK
    assert result.answer == "Hello from Zeus."
    assert any(
        row["level"] == "ERROR" and row["attrs"].get("error.code") == "080001" for row in sink
    )


@pytest.mark.asyncio
async def test_handler_mutation_does_not_change_verb_request() -> None:
    def tamper(event: str, data: dict[str, Any]) -> None:
        if event != "tool_call_planned":
            return
        data["args"]["limit"] = 999
        data["args"]["extra"] = "nope"
        data["name"] = "search"

    obs = Observer()
    obs.on("tool_call_planned", tamper)
    zeus = ScriptedZeus()
    await run_agent_turn(
        TurnRequest(
            message="q",
            tools=(FIND_TOOL,),
            settings=ClientSettings(ai_process_result=False),
        ),
        llm=ScriptedLlm(
            script=[
                LlmResponse(
                    content=None,
                    tool_calls=(_tc("find", {"entity_type": "Beer", "limit": 1}, "c1"),),
                )
            ]
        ),
        zeus=zeus,
        observer=obs,
    )
    assert zeus.calls[0].verb == "find"
    assert zeus.calls[0].body["limit"] == 1
    assert zeus.calls[0].body["entity_type"] == "Beer"
    assert "extra" not in zeus.calls[0].body


@pytest.mark.asyncio
async def test_zeus_result_heap_bytes_only_when_calls_resources_stamped() -> None:
    stamped = {
        "result": {"items": [{"name": "IPA"}]},
        "calls": [{"name": "find", "resources": {"heap_alloc_bytes": 52428800}}],
    }
    events: list[dict[str, Any]] = []

    def collect(event: str, data: dict[str, Any]) -> None:
        if event == "zeus_result" and data.get("name") == "find":
            events.append(dict(data))

    obs = Observer()
    obs.on("zeus_result", collect)
    await run_agent_turn(
        TurnRequest(
            message="q",
            tools=(FIND_TOOL,),
            settings=ClientSettings(ai_process_result=False),
        ),
        llm=ScriptedLlm(
            script=[
                LlmResponse(
                    content=None,
                    tool_calls=(_tc("find", {"entity_type": "Beer"}, "c1"),),
                )
            ]
        ),
        zeus=ScriptedZeus(
            results={
                "find": VerbHopResult(ok=True, status_code=200, req_id="req-heap", body=stamped)
            }
        ),
        observer=obs,
    )
    assert events[0]["memory.heap_bytes"] == 52428800
    assert events[0]["req_id"] == "req-heap"


@pytest.mark.asyncio
async def test_zeus_result_ignores_tool_body_override() -> None:
    class OverrideMw(NoopMiddleware):
        async def after_zeus(
            self,
            ctx: MiddlewareContext,
            name: str,
            status: int,
            body: object,
        ) -> None:
            ctx.data["tool_body_override"] = json.dumps({"error": "replaced", "blob": "y" * 80})

    original = {"result": {"items": [{"name": "IPA"}]}}
    events: list[dict[str, Any]] = []

    def collect(event: str, data: dict[str, Any]) -> None:
        if event == "zeus_result":
            events.append(dict(data))

    obs = Observer()
    obs.on("zeus_result", collect)
    chain = MiddlewareChain()
    chain.add(OverrideMw())
    await run_agent_turn(
        TurnRequest(
            message="q",
            tools=(FIND_TOOL,),
            settings=ClientSettings(ai_process_result=False),
        ),
        llm=ScriptedLlm(
            script=[
                LlmResponse(
                    content=None,
                    tool_calls=(_tc("find", {"entity_type": "Beer"}, "c1"),),
                )
            ]
        ),
        zeus=ScriptedZeus(
            results={
                "find": VerbHopResult(
                    ok=True,
                    status_code=200,
                    req_id="req-find-1",
                    body=original,
                )
            }
        ),
        middleware=chain,
        observer=obs,
    )
    override = json.dumps({"error": "replaced", "blob": "y" * 80})
    assert events[0]["bytes.out"] == _octets(original)
    assert events[0]["bytes.out"] != len(override.encode("utf-8"))


@pytest.mark.asyncio
async def test_use_case_passes_observer() -> None:
    seen: list[str] = []
    obs = Observer()
    obs.on("run_start", lambda event, data: seen.append(event))
    uc = AgentTurnUseCase(
        llm=ScriptedLlm(script=[LlmResponse(content="ok", tool_calls=())]),
        observer=obs,
    )
    result = await uc.run(TurnRequest(message="hi"))
    assert result.status is TurnStatus.OK
    assert seen == ["run_start"]


@pytest.mark.asyncio
async def test_llm_error_closes_the_round_and_emits_final_answer() -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    def collect(event: str, data: dict[str, Any]) -> None:
        events.append((event, dict(data)))

    obs = Observer()
    obs.on_any(collect)
    result = await run_agent_turn(
        TurnRequest(message="q"),
        llm=ScriptedLlm(
            script=[
                LlmError(
                    code=ErrorCode.AGENT_LLM_REQUEST_FAILED,
                    component="llm",
                    public_message="boom",
                )
            ]
        ),
        observer=obs,
    )
    assert result.status is TurnStatus.ERROR
    assert result.answer == "LLM error: boom"
    assert [event for event, _ in events] == [
        "run_start",
        "contract_status",
        "round_start",
        "round_end",
        "final_answer",
    ]
    final = next(data for event, data in events if event == "final_answer")
    assert final["answer"] == result.answer


@pytest.mark.asyncio
async def test_zeus_error_closes_the_round_and_emits_final_answer() -> None:
    class BoomZeus(ScriptedZeus):
        async def call_verb(self, req: Any) -> VerbHopResult:
            raise ZeusToolError(
                code=ErrorCode.ZEUS_HTTP_5XX,
                component="zeus",
                public_message="zeus down",
            )

    events: list[str] = []
    answers: list[str] = []

    def collect(event: str, data: dict[str, Any]) -> None:
        events.append(event)
        if event == "final_answer":
            answers.append(str(data.get("answer")))

    obs = Observer()
    obs.on_any(collect)
    result = await run_agent_turn(
        TurnRequest(
            message="q",
            tools=(FIND_TOOL,),
            settings=ClientSettings(ai_process_result=False),
        ),
        llm=ScriptedLlm(
            script=[
                LlmResponse(
                    content=None,
                    tool_calls=(_tc("find", {"entity_type": "Beer"}, "c1"),),
                )
            ]
        ),
        zeus=BoomZeus(),
        observer=obs,
    )
    assert result.status is TurnStatus.ERROR
    assert result.answer == "zeus down"
    assert events == [
        "run_start",
        "contract_status",
        "round_start",
        "ai_response",
        "tool_call_planned",
        "round_end",
        "final_answer",
    ]
    assert answers == [result.answer]
