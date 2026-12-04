"""Insight journal append failures stay on the turn notes."""

from __future__ import annotations

from zeus_client.application.insight_hop import InsightApplied, record_insight_journal


def _applied() -> InsightApplied:
    return InsightApplied(
        active=True,
        source="file",
        path="",
        spec_id="pour-rows",
        ok=True,
        warnings=[],
        errors=[],
        items=[],
        dropped_rows=0,
        raw_preview="",
        text_chars=4,
        item_count=0,
    )


def test_record_insight_journal_notes_a_failure() -> None:
    notes: list[str] = []

    def boom(_event: str, _data: object) -> None:
        raise RuntimeError("disk full")

    record_insight_journal(boom, _applied(), exit_kind="insight_output", notes=notes)
    assert notes == ["insight_output.journal_failed: disk full"]
