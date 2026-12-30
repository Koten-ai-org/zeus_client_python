"""Hub-shaped session-trace inject bag (ZCP-114, ZCP-145)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from zeus_client.application.control_plane_inject import render_rules_block
from zeus_client.application.detective.extract import (
    inject_for_session_trace,
    parse_mini_entity_types,
    sha12,
    slice_block,
)
from zeus_client.config.models import ClientSettings
from zeus_client.domain.rules import freeze_session_rules

_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "system_with_brief_mini.txt"


def _independent_slice(text: str, heading: str) -> str:
    """Oracle slice: heading until next H2 (not this heading), then strip."""
    idx = text.find(heading)
    if idx < 0:
        return ""
    kept: list[str] = []
    for i, ln in enumerate(text[idx:].splitlines()):
        if i > 0 and ln.startswith("## ") and not ln.startswith(heading):
            break
        kept.append(ln)
    return "\n".join(kept).strip()


def test_inject_for_session_trace_hub_shape_golden() -> None:
    sys = _FIXTURE.read_text(encoding="utf-8")
    bag = inject_for_session_trace(system=sys, catalog={})
    mini = _independent_slice(sys, "## MINI-SCHEMA")
    brief = _independent_slice(sys, "## SCOPE BRIEF")
    expected_sha12 = hashlib.sha256(mini.encode("utf-8")).hexdigest()[:12]
    expected_brief = hashlib.sha256(brief.encode("utf-8")).hexdigest()[:12]

    assert bag["source"] == "client_llm"
    assert bag["mini_schema"]["present"] is True
    assert bag["mini_schema"]["sha12"] == expected_sha12
    assert bag["mini_schema"]["sha12"] == sha12(slice_block(sys, "mini"))
    assert "hotel" in bag["mini_schema"]["entity_types"]
    assert bag["mini_schema"]["entity_types"] == [
        "Activity",
        "Airline",
        "Airport",
        "hotel",
        "route",
    ]
    assert bag["system_chars"] == len(sys.encode("utf-8"))
    assert bag["scope_brief"]["present"] is True
    assert bag["scope_brief"]["sha12"] == expected_brief
    assert bag["scope_brief"]["scope_line"] == "travel-sample/inventory"
    assert bag["scope_brief"]["mode_line"] == "analytics"
    assert bag["scope_brief"]["chars"] == len(brief.encode("utf-8"))
    assert bag["mini_schema"]["chars"] == len(mini.encode("utf-8"))
    assert bag["scope_brief"]["preview"].startswith("## SCOPE BRIEF")
    assert bag["mini_schema"]["preview"].startswith("## MINI-SCHEMA")
    assert "text" not in bag["scope_brief"]
    assert "text" not in bag["mini_schema"]
    assert bag["mini_schema"]["sha12"] != hashlib.sha256(sys.encode("utf-8")).hexdigest()[:12]


def test_inject_entity_types_from_mini_text_not_catalog() -> None:
    sys = _FIXTURE.read_text(encoding="utf-8")
    bag = inject_for_session_trace(
        system=sys,
        catalog={"mini_entity_types": ["Nope"], "has_mini_schema": True},
    )
    assert "Nope" not in bag["mini_schema"]["entity_types"]
    assert parse_mini_entity_types(slice_block(sys, "mini")) == bag["mini_schema"]["entity_types"]


def test_inject_absent_sections() -> None:
    bag = inject_for_session_trace(system="You are helpful. No markers.")
    assert bag["scope_brief"] == {"present": False, "chars": 0}
    assert bag["mini_schema"] == {"present": False, "chars": 0}
    assert "sha12" not in bag["scope_brief"]
    assert "sha12" not in bag["mini_schema"]
    assert bag["system_chars"] == len(b"You are helpful. No markers.")


def test_inject_rewind_includes_capped_text() -> None:
    sys = _FIXTURE.read_text(encoding="utf-8")
    slim = inject_for_session_trace(system=sys, rewind=False)
    fat = inject_for_session_trace(system=sys, rewind=True)
    assert "text" not in slim["mini_schema"]
    assert "text" not in slim["scope_brief"]
    assert fat["mini_schema"]["text"].startswith("## MINI-SCHEMA")
    assert fat["scope_brief"]["text"].startswith("## SCOPE BRIEF")
    assert "truncated" not in fat["mini_schema"]
    assert fat["mini_schema"]["sha12"] == slim["mini_schema"]["sha12"]


def test_inject_rewind_caps_text_at_96_kib(monkeypatch) -> None:
    from zeus_client.application.detective import extract as extract_mod

    sys = _FIXTURE.read_text(encoding="utf-8")
    monkeypatch.setattr(extract_mod, "INJECT_SECTION_MAX_BYTES", 32)
    bag = extract_mod.inject_for_session_trace(system=sys, rewind=True)
    assert bag["mini_schema"]["truncated"] is True
    assert bag["mini_schema"]["text"].endswith("…[truncated]")
    # 32-byte cap + truncation marker, not the full mini slice.
    assert len(bag["mini_schema"]["text"].encode("utf-8")) < len(
        slice_block(sys, "mini").encode("utf-8")
    )


def test_slice_block_rules_stops_before_next_heading() -> None:
    src = (
        "## SCOPE BRIEF\n"
        "scope: beer\n\n"
        "## MINI-SCHEMA\n"
        "### Beer\n\n"
        "## Rules\n"
        "- (a_early) alpha\n\n"
        "## Output request\n"
        "Fields:\n"
    )
    rules = slice_block(src, "rules")
    assert rules.startswith("## Rules")
    assert "## Output request" not in rules
    assert "- (a_early) alpha" in rules
    assert "## Rules" not in slice_block(src, "brief")
    assert "## Rules" not in slice_block(src, "mini")
    assert "a_early" not in slice_block(src, "brief")
    assert "a_early" not in slice_block(src, "mini")

    between = (
        "## SCOPE BRIEF\nscope: beer\n\n## Rules\n- (a_early) alpha\n\n## MINI-SCHEMA\n### Beer\n"
    )
    assert "## Rules" not in slice_block(between, "brief")
    assert "a_early" not in slice_block(between, "brief")
    assert "## Rules" not in slice_block(between, "mini")
    assert slice_block(between, "rules").startswith("## Rules")
    assert "## MINI-SCHEMA" not in slice_block(between, "rules")


def test_slice_block_rules_ignores_earlier_mention() -> None:
    """Company context can say '## Rules' before the real heading."""
    src = (
        "## SCOPE BRIEF\n"
        "scope: beer\n\n"
        "## Company context\n\n"
        "see the ## Rules section before you answer\n\n"
        "## Rules\n"
        "- (a_early) alpha\n\n"
        "## Output request\n"
        "Fields:\n"
    )
    rules = slice_block(src, "rules")
    assert rules.startswith("## Rules")
    assert rules.splitlines()[0].strip() == "## Rules"
    assert "see the" not in rules
    assert "Company context" not in rules
    assert "- (a_early) alpha" in rules
    assert "## Output request" not in rules
    assert slice_block("see the ## Rules section\n\n## Ruleset\nnope\n", "rules") == ""
    bag = inject_for_session_trace(
        system=src,
        rewind=True,
        ruleset_id="rules:testpack",
        rule_ids=["a_early"],
    )
    assert bag["rules"]["text"] == rules
    assert bag["rules"]["sha12"] == sha12(rules)
    assert bag["rules"]["preview"].startswith("## Rules")
    assert "see the" not in bag["rules"]["text"]
    assert "see the" not in bag["rules"]["preview"]


def _frozen_rules_prompt() -> tuple[str, dict[str, str], str]:
    """Prompt whose ## Rules block is the rendered frozen pack, then ## Output request."""
    pack, rid = freeze_session_rules(
        ClientSettings(
            rules={"z_late": "zeta rule", "a_early": "alpha rule"},
            ruleset_id="rules:testpack",
        )
    )
    rendered = render_rules_block(pack)
    system = (
        "## SCOPE BRIEF\n"
        "scope: beer\n"
        "mode: analytics\n\n"
        "## MINI-SCHEMA\n"
        "### Beer\n\n"
        "## Session settings\n\n"
        f"ruleset_id={rid}\n\n"
        f"{rendered}\n\n"
        "## Output request\n\n"
        "Fields:\n"
    )
    return system, pack, rid


def _rendered_ids(rendered: str) -> list[str]:
    ids: list[str] = []
    for line in rendered.splitlines():
        if line.startswith("- ("):
            ids.append(line.split(")", 1)[0][len("- (") :])
    return ids


def test_inject_rules_present_matches_frozen_pack_render_order() -> None:
    system, pack, rid = _frozen_rules_prompt()
    # Pass reversed key order; the bag must store render order (sorted keys).
    bag = inject_for_session_trace(
        system=system,
        rewind=False,
        ruleset_id=rid,
        rule_ids=list(reversed(list(pack.keys()))),
    )
    rules = bag["rules"]
    rendered = render_rules_block(pack)
    assert rules["present"] is True
    assert rules["chars"] == len(slice_block(system, "rules").encode("utf-8"))
    assert rules["sha12"] == sha12(slice_block(system, "rules"))
    assert rules["preview"].startswith("## Rules")
    assert len(rules["preview"]) <= 400
    assert rules["ruleset_id"] == rid == "rules:testpack"
    assert rules["ids"] == sorted(pack.keys())
    assert rules["ids"] == _rendered_ids(rendered)
    assert rules["ids"] == sorted(rules["ids"])
    assert rid not in slice_block(system, "rules")
    assert "ruleset_id" not in slice_block(system, "rules")
    assert "## Output request" not in slice_block(system, "rules")
    assert "business_rules_triggers" not in rules
    assert "text" not in rules
    assert "truncated" not in rules


def test_inject_rules_absent_is_present_false() -> None:
    bag = inject_for_session_trace(
        system="## SCOPE BRIEF\nscope: beer\n\n## MINI-SCHEMA\n### Beer\n",
        ruleset_id="rules:unused",
        rule_ids=["a_early"],
        rewind=True,
    )
    assert bag["rules"] == {"present": False, "chars": 0}
    assert "text" not in bag["rules"]
    assert "sha12" not in bag["rules"]
    assert "ruleset_id" not in bag["rules"]
    assert "ids" not in bag["rules"]


def test_inject_rules_slim_omits_text_rewind_includes_capped() -> None:
    system, pack, rid = _frozen_rules_prompt()
    ids = list(pack.keys())
    slim = inject_for_session_trace(system=system, rewind=False, ruleset_id=rid, rule_ids=ids)
    fat = inject_for_session_trace(system=system, rewind=True, ruleset_id=rid, rule_ids=ids)
    assert "text" not in slim["rules"]
    assert fat["rules"]["text"].startswith("## Rules")
    assert "## Output request" not in fat["rules"]["text"]
    assert "truncated" not in fat["rules"]
    assert fat["rules"]["sha12"] == slim["rules"]["sha12"]
    assert fat["rules"]["ids"] == sorted(pack.keys())
    assert fat["rules"]["ruleset_id"] == rid
    assert fat["rules"]["text"] == slice_block(system, "rules")


def test_inject_rules_rewind_sets_truncation_flag(monkeypatch) -> None:
    from zeus_client.application.detective import extract as extract_mod

    body = "- (a_early) " + ("x" * 200)
    system = f"## Rules\n{body}\n\n## Output request\nFields:\n"
    monkeypatch.setattr(extract_mod, "INJECT_SECTION_MAX_BYTES", 32)
    bag = extract_mod.inject_for_session_trace(
        system=system,
        rewind=True,
        ruleset_id="rules:testpack",
        rule_ids=["a_early"],
    )
    full = slice_block(system, "rules")
    assert bag["rules"]["truncated"] is True
    assert bag["rules"]["text"].endswith("…[truncated]")
    assert bag["rules"]["text"].startswith("## Rules")
    assert "## Output request" not in bag["rules"]["text"]
    assert len(bag["rules"]["text"].encode("utf-8")) < len(full.encode("utf-8"))
    assert bag["rules"]["chars"] == len(full.encode("utf-8"))
    assert bag["rules"]["sha12"] == sha12(full)
    assert bag["rules"]["ids"] == ["a_early"]
    assert bag["rules"]["ruleset_id"] == "rules:testpack"
