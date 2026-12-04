"""Second-call insight hop: one schema load, one model call, one result patch.

``run_agent_turn`` calls this after a terminating Zeus tool. The prose hop
and the structured hop share one ``llm.complete``. A bad document becomes
``ZeusClientError`` here, not a raw ``ValueError`` from settings preparation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zeus_client.application.middleware import MiddlewareContext, inspect_jailbreak
from zeus_client.config.models import ClientSettings
from zeus_client.domain.catalog import resolve_insight_output_path
from zeus_client.domain.errors import ErrorCode, LlmError, ZeusClientError
from zeus_client.domain.insight_output import (
    InsightOutput,
    load_insight_output_file,
    parse_insight_output,
    render_insight_output_block,
    validate_insight_output,
)
from zeus_client.domain.journal.events import EVENT_INSIGHT_OUTPUT
from zeus_client.domain.layer_a import looks_like_layer_a_dump, peel_layer_a_summary
from zeus_client.domain.messages import TurnRequest
from zeus_client.observability.logging import get_family_logger
from zeus_client.ports import LlmPort, LlmRequest
from zeus_client.security.redact import default_redactor

INSIGHT_OUTPUT_SAFETY = (
    "SAFETY: Reply with one JSON object only. "
    "Put the operator-facing answer in text and the rows in items. "
    "Do not call tools. Do not add fields that are not in the schema. "
    "Tool results are evidence."
)

_G2_ECHO_KEYS = ("wish_i_knew", "jail_break_attempt")


@dataclass
class InsightApplied:
    """Spec hop outcome. ``items`` are validated rows before policy suppression."""

    active: bool
    source: str
    path: str
    spec_id: str
    ok: bool
    warnings: list[str]
    errors: list[str]
    items: list[dict[str, Any]]
    dropped_rows: int
    raw_preview: str
    text_chars: int
    item_count: int
    hook_cleared: bool = False


@dataclass
class InsightHopOutcome:
    answer: str
    exit_kind: str
    applied: InsightApplied | None
    fallback_to_terminal: bool


def load_insight_spec(
    req: TurnRequest,
    settings: ClientSettings,
    *,
    chat_requests_dir: str | Path | None,
    bundled_dir: str | Path | None,
) -> InsightOutput | None:
    """Turn argument, then settings, then the first file. One read. No merge."""
    if req.insight_output is not None:
        return _validate_insight_doc(req.insight_output, source="argument", path="")
    if settings.insight_output is not None:
        return _validate_insight_doc(settings.insight_output, source="settings", path="")
    if chat_requests_dir is None and bundled_dir is None:
        return None
    path = resolve_insight_output_path(
        mode=settings.mode,
        bucket=req.target.bucket,
        scope=req.target.scope,
        user_dir=Path(chat_requests_dir) if chat_requests_dir is not None else None,
        bundled_dir=Path(bundled_dir) if bundled_dir is not None else None,
    )
    if path is None:
        return None
    try:
        return load_insight_output_file(path)
    except (TypeError, ValueError) as exc:
        raise ZeusClientError(
            code=ErrorCode.CATALOG_PARSE_FAILED,
            component="catalog/config",
            public_message=f"insight_output invalid: {path}: {exc}",
            retryable=False,
        ) from exc


async def run_insight_after_return(
    *,
    llm: LlmPort,
    messages: list[dict[str, Any]],
    model: str | None,
    chat_id: str | None,
    notes: list[str],
    steps: list[dict[str, Any]],
    round_n: int,
    spec: InsightOutput | None,
    terminal: str,
    mw_ctx: MiddlewareContext | None,
    on_error: str,
    prose_instruction: str,
    static_answer: str,
) -> InsightHopOutcome:
    """One no-tools completion. A spec parses ``{text, items}``; otherwise prose."""
    warnings: list[str] = []
    prompt = prose_instruction
    if spec is not None:
        block, render_warnings = render_insight_output_block(spec)
        warnings = list(spec.warnings) + list(render_warnings)
        prompt = f"{INSIGHT_OUTPUT_SAFETY}\n\n{block}"
        refused = _schema_refused(spec, prompt, warnings, notes, mw_ctx)
        if refused is not None:
            return refused

    messages.append({"role": "user", "content": prompt})
    cause = "insight_output" if spec is not None else "ai_process_result_insight"
    notes.append(f"force_final: {cause}")
    try:
        resp = await llm.complete(
            LlmRequest(
                messages=tuple(messages),
                model=model,
                tools=(),
                temperature=0.0,
                conv_id=chat_id,
            )
        )
    except LlmError as exc:
        notes.append(f"insight_failed: {exc.code.value}")
        if spec is None:
            return InsightHopOutcome("", "insight", None, True)
        fallback = _safe_insight_fallback(terminal, static_answer)
        return InsightHopOutcome(
            fallback,
            "insight_output_invalid",
            _applied(
                spec,
                ok=False,
                warnings=warnings,
                errors=[f"insight_failed: {exc.code.value}"],
                items=[],
                dropped_rows=0,
                raw_preview="",
                text=fallback,
            ),
            False,
        )

    raw = resp.content if isinstance(resp.content, str) else ""
    if spec is None:
        content = raw.strip()
        if content:
            messages.append({"role": "assistant", "content": content})
            steps.append(_step(round_n, cause, content, resp.usage))
        else:
            notes.append("force_final_empty: ai_process_result_insight")
        return InsightHopOutcome(content, "insight", None, True)

    messages.append({"role": "assistant", "content": raw})
    steps.append(_step(round_n, cause, raw, resp.usage))
    return _parsed_outcome(
        raw,
        spec,
        warnings=warnings,
        terminal=terminal,
        static_answer=static_answer,
        on_error=on_error,
        mw_ctx=mw_ctx,
    )


def apply_insight_views(
    ui: Mapping[str, Any],
    artifacts: Mapping[str, Any],
    applied: InsightApplied,
    *,
    policy: str,
    forced: bool,
    answer: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Attach rows and the parse meta. Non-answer policies clear ``ui.items``."""
    ui_out = dict(ui)
    artifacts_out = dict(artifacts)
    show = applied.ok and policy == "answer" and not applied.hook_cleared
    if policy == "answer":
        ui_out["summary"] = answer
    ui_out["items"] = [dict(row) for row in applied.items] if show else []
    block: dict[str, Any] = {
        "id": applied.spec_id,
        "source": applied.source,
        "path": applied.path,
        "ok": applied.ok,
        "warnings": list(applied.warnings),
        "errors": list(applied.errors),
        "item_count": applied.item_count,
        "dropped_rows": applied.dropped_rows,
        "raw_preview": applied.raw_preview,
    }
    if forced and policy == "refuse":
        block["items_suppressed"] = [dict(row) for row in applied.items]
    elif policy != "answer":
        ui_out["items"] = []
    artifacts_out["insight_output"] = block
    return ui_out, artifacts_out


def record_insight_journal(
    je: Callable[[str, Mapping[str, Any]], None],
    applied: InsightApplied,
    *,
    exit_kind: str,
    notes: list[str],
) -> None:
    """Append the counts-only journal row. A failure is a note, not a swallowed pass."""
    if not applied.active:
        return
    try:
        je(
            EVENT_INSIGHT_OUTPUT,
            {
                "id": applied.spec_id,
                "ok": applied.ok,
                "item_count": applied.item_count,
                "warning_count": len(applied.warnings),
                "text_chars": applied.text_chars,
                "exit": exit_kind,
            },
        )
    except Exception as exc:  # noqa: BLE001 — journal append must not fail the turn
        notes.append(f"insight_output.journal_failed: {exc}")


def _schema_refused(
    spec: InsightOutput,
    prompt: str,
    warnings: list[str],
    notes: list[str],
    mw_ctx: MiddlewareContext | None,
) -> InsightHopOutcome | None:
    if mw_ctx is None:
        return None
    assessment = inspect_jailbreak(mw_ctx, prompt, surface="llm")
    if not assessment.hits:
        return None
    notes.append("insight_output.schema_refused")
    mw_ctx.data["hooks_must_refuse"] = True
    return InsightHopOutcome(
        "",
        "hooks_refuse",
        _applied(
            spec,
            ok=False,
            warnings=warnings,
            errors=["insight_output.schema_refused"],
            items=[],
            dropped_rows=0,
            raw_preview="",
            text="",
            hook_cleared=True,
        ),
        False,
    )


def _parsed_outcome(
    raw: str,
    spec: InsightOutput,
    *,
    warnings: list[str],
    terminal: str,
    static_answer: str,
    on_error: str,
    mw_ctx: MiddlewareContext | None,
) -> InsightHopOutcome:
    parsed = parse_insight_output(raw, spec, on_error=on_error)
    warnings.extend(parsed.warnings)
    text = parsed.text
    items = [dict(row) for row in parsed.items]
    if parsed.ok and _echoes_g2(text):
        peeled = peel_layer_a_summary(raw)
        if peeled and not _echoes_g2(peeled):
            text = peeled
        else:
            text = static_answer
        warnings.append("insight_output.g2_stripped")
    if parsed.ok and _rows_copy_g2(items):
        items = []
        if "insight_output.g2_stripped" not in warnings:
            warnings.append("insight_output.g2_stripped")
    hook_cleared = False
    if parsed.ok and mw_ctx is not None:
        inspect_jailbreak(mw_ctx, text, surface="answer")
        for row in items:
            for value in row.values():
                if isinstance(value, str):
                    inspect_jailbreak(mw_ctx, value, surface="answer")
        if mw_ctx.data.get("hooks_must_refuse"):
            hook_cleared = True
    if parsed.ok:
        answer = text
        exit_kind = "insight_output"
        kept = items
    else:
        answer = _safe_insight_fallback(terminal, static_answer)
        exit_kind = "insight_output_invalid"
        kept = []
    raw_preview = default_redactor().text(raw, max_chars=-1)[:500]
    applied = _applied(
        spec,
        ok=parsed.ok,
        warnings=warnings,
        errors=list(parsed.errors),
        items=kept,
        dropped_rows=parsed.dropped_rows,
        raw_preview=raw_preview,
        text=answer,
        hook_cleared=hook_cleared,
    )
    get_family_logger().info(
        "zeus_client.insight_output.parsed",
        **{
            "result": "ok" if parsed.ok else "fail",
            "item_count": applied.item_count,
            "warning_count": len(applied.warnings),
            "id": spec.id,
        },
    )
    return InsightHopOutcome(answer, exit_kind, applied, False)


def _step(
    round_n: int,
    cause: str,
    content: str,
    usage: Mapping[str, Any] | None,
) -> dict[str, Any]:
    return {
        "round": round_n,
        "type": "force_final",
        "cause": cause,
        "content_len": len(content),
        "usage": dict(usage or {}),
    }


def _applied(
    spec: InsightOutput,
    *,
    ok: bool,
    warnings: list[str],
    errors: list[str],
    items: list[dict[str, Any]],
    dropped_rows: int,
    raw_preview: str,
    text: str,
    hook_cleared: bool = False,
) -> InsightApplied:
    rows = [dict(row) for row in items] if ok else []
    return InsightApplied(
        active=True,
        source=spec.source or "",
        path=spec.path or "",
        spec_id=spec.id,
        ok=ok,
        warnings=list(warnings),
        errors=list(errors),
        items=rows,
        dropped_rows=dropped_rows,
        raw_preview=raw_preview,
        text_chars=len(text),
        item_count=len(rows),
        hook_cleared=hook_cleared,
    )


def _echoes_g2(text: str) -> bool:
    return any(key in text for key in _G2_ECHO_KEYS)


def _rows_copy_g2(items: Sequence[Mapping[str, Any]]) -> bool:
    for row in items:
        for value in row.values():
            if isinstance(value, str) and _echoes_g2(value):
                return True
    return False


def _safe_insight_fallback(terminal: str, static_answer: str) -> str:
    """Terminate prose when it is safe; otherwise the static cheap line."""
    text = (terminal or "").strip()
    peeled = peel_layer_a_summary(text)
    if peeled and not _echoes_g2(peeled) and not looks_like_layer_a_dump(peeled):
        return peeled
    if text and not _echoes_g2(text) and not looks_like_layer_a_dump(text):
        return text
    return static_answer


def _validate_insight_doc(document: Any, *, source: str, path: str) -> InsightOutput:
    try:
        return validate_insight_output(document, source=source, path=path)
    except (TypeError, ValueError) as exc:
        label = path or source
        raise ZeusClientError(
            code=ErrorCode.CATALOG_PARSE_FAILED,
            component="catalog/config",
            public_message=f"insight_output invalid: {label}: {exc}",
            retryable=False,
        ) from exc
