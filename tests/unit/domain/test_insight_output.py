"""zeus.insight_output.v1 load, render, and parse (ZCP-141)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from zeus_client.domain.insight_output import (
    load_insight_output_file,
    parse_insight_output,
    render_insight_output_block,
    validate_insight_output,
)


def _doc() -> dict:
    return {
        "_format": "zeus.insight_output.v1",
        "id": "pour-rows",
        "text": {
            "type": "string",
            "description": "Operator-facing answer.",
            "max_chars": 80,
        },
        "items": {
            "type": "array",
            "description": "Rows for the UI.",
            "min_items": 0,
            "max_items": 20,
            "items": {
                "type": "object",
                "required": ["name", "abv"],
                "fields": {
                    "name": {"type": "string", "description": "Beer name."},
                    "abv": {"type": "number", "description": "Alcohol by volume."},
                    "note": {
                        "type": ["string", "null"],
                        "description": "Optional note.",
                    },
                },
            },
        },
        "rules": ["Use only tool evidence."],
    }


def test_public_import_validate_and_parse() -> None:
    from zeus_client import parse_insight_output as parse_pub
    from zeus_client import validate_insight_output as validate_pub

    spec = validate_pub(_doc())
    parsed = parse_pub('{"text":"ok","items":[]}', spec)
    assert spec.id == "pour-rows"
    assert parsed.ok is True


def test_type_only_field_names_the_field() -> None:
    doc = _doc()
    doc["items"]["items"]["fields"]["abv"] = {"type": "number"}
    with pytest.raises(ValueError, match="abv") as exc:
        validate_insight_output(doc)
    assert "type-only" in str(exc.value)


def test_chat_request_keys_are_rejected() -> None:
    for key in ("messages", "summary", "_hash", "output_request"):
        doc = _doc()
        doc[key] = []
        with pytest.raises(ValueError, match=key):
            validate_insight_output(doc)


def test_text_description_hard_cap_is_80_words() -> None:
    doc = _doc()
    doc["text"]["description"] = " ".join(f"w{i}" for i in range(90))
    spec = validate_insight_output(doc)
    assert len(spec.text_description.split()) == 80
    assert any("truncated" in warning for warning in spec.warnings)

    soft = _doc()
    soft["text"]["description"] = " ".join(f"w{i}" for i in range(41))
    soft_spec = validate_insight_output(soft)
    assert len(soft_spec.text_description.split()) == 41
    assert any("soft budget" in warning for warning in soft_spec.warnings)


def test_load_file_sets_source_and_path(tmp_path: Path) -> None:
    path = tmp_path / "insight_output_analytics.json"
    path.write_text(json.dumps(_doc()), encoding="utf-8")
    spec = load_insight_output_file(path)
    assert spec.source == "file"
    assert spec.path == str(path)
    assert spec.id == "pour-rows"
    assert spec.fields[2].render_type() == "string or null"


def test_load_rejects_over_16kb(tmp_path: Path) -> None:
    path = tmp_path / "insight_output.json"
    path.write_bytes(b"{" + b"x" * 17000)
    with pytest.raises(ValueError, match="16 KB"):
        load_insight_output_file(path)


def test_render_is_one_block_without_the_raw_file() -> None:
    spec = validate_insight_output(_doc())
    block, warnings = render_insight_output_block(spec)
    assert block.startswith("## Insight output\n")
    assert "- name (string, required): Beer name." in block
    assert "- note (string or null, optional): Optional note." in block
    assert "Rules for this reply:" in block
    assert "- Use only tool evidence." in block
    last = block.strip().splitlines()[-1]
    assert "\n" not in last
    assert '"..."' in last
    assert "null" in last
    assert "_format" not in block
    assert "zeus.insight_output.v1" not in block
    assert warnings == []


def test_render_hard_truncates_at_2500() -> None:
    doc = _doc()
    doc["items"]["items"]["fields"] = {
        f"f{i}": {"type": "string", "description": "word " * 80} for i in range(12)
    }
    doc["items"]["items"].pop("required", None)
    spec = validate_insight_output(doc)
    block, warnings = render_insight_output_block(spec)
    assert len(block) <= 2500
    assert block.startswith("## Insight output")
    assert any("truncated to 2500" in warning for warning in warnings)


def test_parse_fence_and_empty_items() -> None:
    spec = validate_insight_output(_doc())
    raw = "```json\n" + json.dumps({"text": "Pour the IPA.", "items": []}) + "\n```"
    parsed = parse_insight_output(raw, spec)
    assert parsed.ok is True
    assert parsed.text == "Pour the IPA."
    assert parsed.items == ()


def test_parse_drops_abv_string_and_keeps_the_valid_row() -> None:
    spec = validate_insight_output(_doc())
    raw = json.dumps(
        {
            "text": "Two rows.",
            "items": [
                {"name": "IPA", "abv": "high"},
                {"name": "Stout", "abv": 5},
            ],
        }
    )
    parsed = parse_insight_output(raw, spec)
    assert parsed.ok is True
    assert list(parsed.items) == [{"name": "Stout", "abv": 5}]
    assert "insight_output.row_dropped" in parsed.warnings
    assert parsed.dropped_rows == 1


def test_parse_max_items_keeps_the_first_two_of_five() -> None:
    doc = _doc()
    doc["items"]["max_items"] = 2
    spec = validate_insight_output(doc)
    raw = json.dumps(
        {
            "text": "Five.",
            "items": [{"name": f"b{i}", "abv": i} for i in range(5)],
        }
    )
    parsed = parse_insight_output(raw, spec)
    assert parsed.ok is True
    assert [row["name"] for row in parsed.items] == ["b0", "b1"]
    assert "insight_output.items_truncated" in parsed.warnings


def test_parse_layer_a_object_is_not_ok() -> None:
    spec = validate_insight_output(_doc())
    raw = json.dumps(
        {
            "summary": "Found beers",
            "confidence": "high",
            "policy_action": "answer",
            "wish_i_knew": "hidden",
            "query_decomposition": {"intent": "List"},
            "decomposition": {"targets": []},
        }
    )
    parsed = parse_insight_output(raw, spec)
    assert parsed.ok is False
    assert parsed.items == ()
    assert parsed.text == ""


def test_parse_does_not_coerce_text_and_scans_a_balanced_object() -> None:
    spec = validate_insight_output(_doc())
    coerced = parse_insight_output(json.dumps({"text": 12, "items": []}), spec)
    assert coerced.ok is False
    assert coerced.items == ()

    scanned = parse_insight_output(
        'preface {"text": "Pour.", "items": [], "extra": 1} trailing',
        spec,
    )
    assert scanned.ok is True
    assert scanned.text == "Pour."
    assert any(warning.startswith("insight_output.extra_keys:") for warning in scanned.warnings)


def test_parse_truncates_text_and_strips_unknown_keys_once() -> None:
    spec = validate_insight_output(_doc())
    raw = json.dumps(
        {
            "text": "a" * 100,
            "items": [
                {"name": "IPA", "abv": 6, "extra": 1},
                {"name": "Stout", "abv": 5, "extra": 2},
            ],
        }
    )
    parsed = parse_insight_output(raw, spec)
    assert parsed.ok is True
    assert len(parsed.text) == 80
    assert parsed.text.endswith("…")
    assert "insight_output.text_truncated" in parsed.warnings
    assert list(parsed.items) == [
        {"name": "IPA", "abv": 6},
        {"name": "Stout", "abv": 5},
    ]
    assert "insight_output.additional_properties:extra" in parsed.warnings


def _design_example() -> dict:
    """§12.6.2 beer-card file. ``title`` is stored nowhere and not rendered."""
    return {
        "_format": "zeus.insight_output.v1",
        "id": "beer-card-v1",
        "title": "Beer cards after Pour",
        "rules": [
            "Use only values present in the Zeus tool results already in this conversation.",
            "One object per beer you keep. Omit a beer that does not match the user's constraints.",
            "If the tool result is empty, return an empty items array and say so in text.",
            "Do not invent a brewery, a style, a price, or a rating.",
        ],
        "text": {
            "type": "string",
            "description": (
                "Short answer for the chat bubble. Name the count and the most useful fact. "
                "Leave the table to items."
            ),
            "max_chars": 600,
        },
        "items": {
            "type": "array",
            "description": "Rows the beer list should render after processing.",
            "min_items": 0,
            "max_items": 12,
            "items": {
                "type": "object",
                "additional_properties": False,
                "required": ["name"],
                "fields": {
                    "name": {
                        "type": "string",
                        "description": "Beer name from the tool result.",
                    },
                    "style": {
                        "type": ["string", "null"],
                        "description": "Style string from the tool result, or null if absent.",
                    },
                    "abv": {
                        "type": ["number", "null"],
                        "description": "ABV number from the tool result, or null if absent.",
                    },
                    "why": {
                        "type": "string",
                        "description": (
                            "One short clause, grounded in fields on that same row, "
                            "saying why it matches the question."
                        ),
                    },
                },
            },
        },
    }


def test_design_example_keeps_a_name_only_row() -> None:
    spec = validate_insight_output(_design_example())
    block, warnings = render_insight_output_block(spec)
    assert "Beer cards after Pour" not in block
    assert "- name (string, required): Beer name from the tool result." in block
    assert "- style (string or null, optional):" in block
    assert "- abv (number or null, optional):" in block
    assert "- why (string, optional):" in block
    assert warnings == []
    parsed = parse_insight_output(
        json.dumps(
            {
                "text": "One beer.",
                "items": [
                    {"name": "IPA"},
                    {"style": "stout"},
                ],
            }
        ),
        spec,
    )
    assert parsed.ok is True
    assert list(parsed.items) == [{"name": "IPA"}]
    assert parsed.dropped_rows == 1


def test_empty_required_string_drops_the_row() -> None:
    spec = validate_insight_output(_doc())
    parsed = parse_insight_output(
        json.dumps(
            {
                "text": "One.",
                "items": [
                    {"name": "  ", "abv": 5},
                    {"name": "Stout", "abv": 5},
                ],
            }
        ),
        spec,
    )
    assert parsed.ok is True
    assert list(parsed.items) == [{"name": "Stout", "abv": 5}]
    assert parsed.dropped_rows == 1


def test_rules_and_field_descriptions_hard_cap_at_80_words() -> None:
    doc = _doc()
    long = " ".join(f"w{i}" for i in range(90))
    doc["rules"] = [long]
    doc["items"]["items"]["fields"]["name"]["description"] = long
    spec = validate_insight_output(doc)
    name = next(field for field in spec.fields if field.name == "name")
    assert len(spec.rules[0].split()) == 80
    assert len(name.description.split()) == 80
    assert any(
        warning.startswith("insight_output.rules truncated hard") for warning in spec.warnings
    )
    assert any(
        warning.startswith("insight_output.field.name.description truncated hard")
        for warning in spec.warnings
    )


def test_per_field_required_points_at_items_required() -> None:
    doc = _doc()
    doc["items"]["items"]["fields"]["note"]["required"] = False
    with pytest.raises(ValueError, match="items.required"):
        validate_insight_output(doc)
