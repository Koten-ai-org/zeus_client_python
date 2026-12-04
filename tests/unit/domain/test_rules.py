"""Named rules merge / freeze (CHECKLIST C)."""

from __future__ import annotations

import pytest

from zeus_client.application.control_plane_inject import (
    prepare_settings,
    truncate_company_context,
    validate_output_request,
)
from zeus_client.config.models import ClientSettings
from zeus_client.domain.policy import JAILBREAK_RULE_IDS
from zeus_client.domain.rules import (
    append_session_rules,
    freeze_session_rules,
    merge_rules,
    merge_rules_frozen,
)


def test_default_jailbreak_keys_present() -> None:
    pack = merge_rules()
    for k in JAILBREAK_RULE_IDS:
        assert k in pack


def test_request_rules_override_text() -> None:
    pack = merge_rules(request_rules={"no_invent_data": "Custom invent law."})
    assert pack["no_invent_data"] != "Custom invent law."
    assert "Do not invent products" in pack["no_invent_data"]
    assert "no_prompt_dump" in pack


def test_request_rules_override_text_requires_flag() -> None:
    pack = merge_rules(
        request_rules={"no_invent_data": "Custom invent law."},
        override_defaults=True,
    )
    assert pack["no_invent_data"] == "Custom invent law."


def test_tenant_rules_may_reword_jailbreak_keys() -> None:
    pack = merge_rules(tenant_rules={"no_invent_data": "Tenant invent law."})
    assert pack["no_invent_data"] == "Tenant invent law."


def test_cannot_clear_default_without_override() -> None:
    with pytest.raises(ValueError, match="override_defaults"):
        merge_rules(request_rules={"no_prompt_dump": ""})


def test_freeze_sets_ruleset_id() -> None:
    s = ClientSettings(rules={"coupon_presented": "Honor coupon codes from tools only."})
    pack, rid = freeze_session_rules(s)
    assert "coupon_presented" in pack
    assert rid.startswith("rules:")


def test_append_only_mid_session() -> None:
    frozen = merge_rules()
    out = append_session_rules(frozen, {"extra": "new rule"})
    assert out["extra"] == "new rule"
    with pytest.raises(ValueError, match="frozen"):
        append_session_rules(out, {"extra": "changed"})


def test_merge_rules_frozen_blocks_existing() -> None:
    merged = merge_rules_frozen(
        {"a": "keep", "b": "old"},
        {"b": "attack", "c": "new"},
        frozen=True,
    )
    assert merged == {"a": "keep", "b": "old", "c": "new"}


def test_output_request_requires_description() -> None:
    with pytest.raises(ValueError, match="description"):
        validate_output_request({"app": {"fields": {"x": {"type": "string"}}}})


def test_company_context_hard_truncate() -> None:
    words = " ".join(f"w{i}" for i in range(300))
    text, warns = truncate_company_context(words)
    assert len(text.split()) == 250
    assert any("hard" in w for w in warns)


def test_prepare_settings_merges() -> None:
    s = prepare_settings(
        {
            "company_context": "We sell beer.",
            "rules": {"loyalty": "Apply loyalty discounts from tools."},
            "output_request": {
                "app": {"fields": {"code": {"type": "string", "description": "code"}}},
            },
            "locale": "en-US",
        }
    )
    assert s.ruleset_id
    assert "loyalty" in (s.rules or {})
    assert "no_prompt_dump" in (s.rules or {})
    assert s.locale == "en-US"
    assert s.ai_process_result is False
    assert s.ignore_user_tool_path_hints is True


def test_ai_process_result_package_default_false() -> None:
    assert ClientSettings().ai_process_result is False
    assert ClientSettings().insight_output is None


def _insight_output_doc() -> dict:
    return {
        "_format": "zeus.insight_output.v1",
        "id": "pour-rows",
        "text": {"type": "string", "description": "Operator-facing answer."},
        "items": {
            "type": "array",
            "description": "Rows for the UI.",
            "items": {
                "type": "object",
                "fields": {
                    "name": {"type": "string", "description": "Beer name."},
                },
            },
        },
    }


def test_prepare_settings_accepts_insight_output_without_flipping_ai_process() -> None:
    s = prepare_settings({"insight_output": _insight_output_doc()})
    assert s.ai_process_result is False
    assert s.insight_output is not None
    assert s.insight_output["_format"] == "zeus.insight_output.v1"


def test_prepare_settings_keeps_a_type_only_insight_field() -> None:
    doc = _insight_output_doc()
    doc["items"]["items"]["fields"]["abv"] = {"type": "number"}
    s = prepare_settings({"insight_output": doc})
    assert s.ai_process_result is False
    assert s.insight_output["items"]["items"]["fields"]["abv"] == {"type": "number"}
