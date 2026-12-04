"""zeus.insight_output.v1 — validate, render, and parse the insight hop.

No HTTP. A document is one whole schema (no field merge). Chat-request keys
and Layer A / G2 names are rejected so the insight hop cannot impersonate
the first return tool.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "INSIGHT_OUTPUT_FORMAT",
    "InsightField",
    "InsightOutput",
    "InsightParse",
    "validate_insight_output",
    "render_insight_output_block",
    "parse_insight_output",
    "load_insight_output_file",
]

INSIGHT_OUTPUT_FORMAT = "zeus.insight_output.v1"
INSIGHT_OUTPUT_HEADING = "## Insight output"

_TEXT_SOFT_WORDS = 40
_TEXT_HARD_WORDS = 80
_TEXT_MAX_CHARS_DEFAULT = 800
_TEXT_MAX_CHARS_MIN = 80
_TEXT_MAX_CHARS_MAX = 2000
_FIELD_MAX_CHARS_DEFAULT = 240
_FIELD_MAX_CHARS_MAX = 500
_MAX_ITEMS_DEFAULT = 20
_MAX_ITEMS_SOFT = 20
_MAX_ITEMS_HARD = 50
_MIN_ITEMS_DEFAULT = 0
_FIELDS_SOFT = 8
_FIELDS_HARD = 12
_RULES_MAX = 8
_ENUM_MAX = 8
_ENUM_VALUE_MAX = 32
_FILE_SOFT_BYTES = 8 * 1024
_FILE_HARD_BYTES = 16 * 1024
_RENDER_TARGET = 1200
_RENDER_HARD = 2500

_CHAT_REQUEST_KEYS = (
    "messages",
    "verbs",
    "_hash",
    "contract",
    "instructions",
    "guidance",
    "output_request",
    "app_output",
    "summary",
)
_ALLOWED_TOP = frozenset({"_format", "id", "title", "text", "items", "rules"})
_SCALAR_TYPES = frozenset({"string", "number", "integer", "boolean"})
_BANNED_FIELD_KEYS = ("format", "formats", "$ref", "allOf", "oneOf", "anyOf")
_RESERVED_FIELDS = frozenset(
    {
        "summary",
        "confidence",
        "query_decomposition",
        "decomposition",
        "policy_action",
        "business_rules_triggers",
        "app_output",
        "wish_i_knew",
        "jail_break_attempt",
        "subject_confidence",
        "hooks_jailbreak_score",
        "text",
        "items",
    }
)
_FIELD_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?```\s*$",
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class InsightField:
    """One items row field. Unions render as ``string or null``."""

    name: str
    type_name: str
    nullable: bool
    description: str
    required: bool = True
    max_chars: int = _FIELD_MAX_CHARS_DEFAULT
    enum: tuple[str, ...] = ()

    def render_type(self) -> str:
        if self.nullable:
            return f"{self.type_name} or null"
        return self.type_name


@dataclass(frozen=True, slots=True)
class InsightOutput:
    """Validated insight schema. ``warnings`` are soft caps, not failures."""

    id: str
    text_description: str
    text_max_chars: int
    items_description: str
    min_items: int
    max_items: int
    additional_properties: bool
    fields: tuple[InsightField, ...]
    rules: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    source: str = ""
    path: str = ""


@dataclass(frozen=True, slots=True)
class InsightParse:
    """Model payload after one fence strip. Warnings do not clear ``ok``."""

    ok: bool
    text: str
    items: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    errors: tuple[str, ...]
    raw_keys: tuple[str, ...]
    dropped_rows: int = 0


def validate_insight_output(
    document: Any,
    *,
    size_bytes: int | None = None,
    source: str = "",
    path: str = "",
) -> InsightOutput:
    """Reject a bad schema. Type-only fields name the field in the error.

    Soft caps warn and, for ``text.description``, truncate. File size above
    16 KB and structural mistakes raise ``TypeError`` or ``ValueError``.
    """
    if not isinstance(document, dict):
        raise TypeError("insight_output must be a dict")
    for key in _CHAT_REQUEST_KEYS:
        if key in document:
            raise ValueError(f"insight_output rejects chat-request key {key!r}")
    for key in document:
        if key not in _ALLOWED_TOP:
            raise ValueError(f"insight_output rejects unknown key {key!r}")
    if document.get("_format") != INSIGHT_OUTPUT_FORMAT:
        raise ValueError(
            f"insight_output _format must be exactly {INSIGHT_OUTPUT_FORMAT!r}"
        )

    size = size_bytes if size_bytes is not None else _json_size(document)
    if size > _FILE_HARD_BYTES:
        raise ValueError(f"insight_output file size {size} exceeds 16 KB")

    warnings: list[str] = []
    if size > _FILE_SOFT_BYTES:
        warnings.append(f"insight_output file size {size} exceeds 8 KB")

    _accept_title(document.get("title"))
    spec_id = _optional_id(document.get("id"))
    rules = _parse_rules(document.get("rules"), warnings)
    text_desc, text_max, text_warns = _parse_text_schema(document.get("text"))
    warnings.extend(text_warns)
    items = _parse_items_schema(document.get("items"), warnings)
    return InsightOutput(
        id=spec_id,
        text_description=text_desc,
        text_max_chars=text_max,
        items_description=items[0],
        min_items=items[1],
        max_items=items[2],
        additional_properties=items[3],
        fields=items[4],
        rules=rules,
        warnings=tuple(warnings),
        source=source,
        path=path,
    )


def render_insight_output_block(spec: InsightOutput) -> tuple[str, list[str]]:
    """One markdown block. No raw file and no sample facts.

    Target 1200 characters. Above 2500, shorten field descriptions from the
    end and warn. The shape example is one line of ``"..."`` and ``null``.
    """
    warnings: list[str] = []
    descriptions = [field.description for field in spec.fields]

    def build(field_descs: list[str]) -> str:
        lines = [
            INSIGHT_OUTPUT_HEADING,
            "",
            f"text (string, max_chars={spec.text_max_chars}): {spec.text_description}",
            "",
            f"items (array, max_items={spec.max_items}): {spec.items_description}",
            "",
        ]
        for field, desc in zip(spec.fields, field_descs, strict=True):
            flag = "required" if field.required else "optional"
            lines.append(f"- {field.name} ({field.render_type()}, {flag}): {desc}")
        if spec.rules:
            lines.append("")
            lines.append("Rules for this reply:")
            for rule in spec.rules:
                lines.append(f"- {rule}")
        lines.append("")
        lines.append(_shape_example(spec.fields))
        return "\n".join(lines)

    text = build(descriptions)
    if len(text) > _RENDER_TARGET:
        warnings.append(
            f"insight_output.render over target ({len(text)} > {_RENDER_TARGET} chars)"
        )
    if len(text) > _RENDER_HARD:
        while len(text) > _RENDER_HARD:
            idx = next((i for i in range(len(descriptions) - 1, -1, -1) if descriptions[i]), None)
            if idx is None:
                break
            current = descriptions[idx]
            cut = max(16, len(current) // 4)
            descriptions[idx] = current[:-cut].rstrip()
            text = build(descriptions)
        if len(text) > _RENDER_HARD:
            text = text[:_RENDER_HARD]
        warnings.append("insight_output.render truncated to 2500")
    return text, warnings


def parse_insight_output(
    raw: str,
    spec: InsightOutput,
    *,
    on_error: str = "strip",
) -> InsightParse:
    """Parse one model payload. Do not coerce ``text``. Warnings do not fail.

    ``ok`` is false when JSON fails, ``text`` or ``items`` has the wrong type,
    ``min_items`` fails, or ``on_error`` is ``fail`` and a value mismatches.
    """
    warnings: list[str] = []
    errors: list[str] = []
    stripped = _strip_one_fence(raw if isinstance(raw, str) else "")
    obj, raw_keys, json_error = _loads_object(stripped)
    if json_error:
        errors.append(json_error)
        return InsightParse(
            ok=False,
            text="",
            items=(),
            warnings=(),
            errors=tuple(errors),
            raw_keys=raw_keys,
        )
    assert obj is not None
    extra = [key for key in obj if key not in {"text", "items"}]
    if extra:
        warnings.append("insight_output.extra_keys:" + ",".join(str(k) for k in extra))

    text_val = obj.get("text")
    items_val = obj.get("items")
    if not isinstance(text_val, str):
        errors.append("insight_output text must be a string")
    if not isinstance(items_val, list):
        errors.append("insight_output items must be an array")
    if not isinstance(text_val, str) or not isinstance(items_val, list):
        return InsightParse(
            ok=False,
            text="",
            items=(),
            warnings=tuple(warnings),
            errors=tuple(errors),
            raw_keys=raw_keys,
        )

    text = text_val
    if len(text) > spec.text_max_chars:
        limit = spec.text_max_chars
        text = text[: limit - 1] + "…"
        warnings.append("insight_output.text_truncated")

    rows_in = list(items_val)
    if len(rows_in) > spec.max_items:
        rows_in = rows_in[: spec.max_items]
        warnings.append("insight_output.items_truncated")

    kept: list[dict[str, Any]] = []
    dropped = 0
    failed = False
    extra_names: list[str] = []
    seen_extra: set[str] = set()
    known = {field.name: field for field in spec.fields}
    for row in rows_in:
        if not isinstance(row, dict):
            dropped += 1
            if on_error == "fail":
                failed = True
                errors.append("insight_output row must be an object")
            continue
        built, row_dropped, row_failed, row_errors = _convert_row(
            row,
            known=known,
            additional_properties=spec.additional_properties,
            on_error=on_error,
            extra_names=extra_names,
            seen_extra=seen_extra,
        )
        errors.extend(row_errors)
        if row_failed:
            failed = True
        if row_dropped or built is None:
            dropped += 1
            continue
        kept.append(built)

    if dropped:
        warnings.append("insight_output.row_dropped")
    if extra_names and not spec.additional_properties:
        warnings.append(
            "insight_output.additional_properties:" + ",".join(sorted(extra_names))
        )

    ok = not failed
    if len(kept) < spec.min_items:
        ok = False
        errors.append(
            f"insight_output min_items {spec.min_items} not met ({len(kept)})"
        )
    if not ok:
        kept = []
    return InsightParse(
        ok=ok,
        text=text,
        items=tuple(kept),
        warnings=tuple(warnings),
        errors=tuple(errors),
        raw_keys=raw_keys,
        dropped_rows=dropped,
    )


def load_insight_output_file(path: str | Path, *, source: str = "file") -> InsightOutput:
    """Read one file. The caller does not try the next path after a failure."""
    file_path = Path(path)
    try:
        data = file_path.read_bytes()
    except OSError as exc:
        raise ValueError(str(exc)) from exc
    size = len(data)
    if size > _FILE_HARD_BYTES:
        raise ValueError(f"insight_output file size {size} exceeds 16 KB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"insight_output is not utf-8: {exc}") from exc
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(str(exc)) from exc
    return validate_insight_output(
        document,
        size_bytes=size,
        source=source,
        path=str(file_path),
    )


def _json_size(document: Mapping[str, Any]) -> int:
    try:
        blob = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"insight_output is not JSON-serializable: {exc}") from exc
    return len(blob)


def _accept_title(raw: Any) -> None:
    """``title`` is a human label. It is not rendered into the hop prompt."""
    if raw is None:
        return
    if not isinstance(raw, str):
        raise TypeError("insight_output title must be a string")


def _optional_id(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str) or not _ID_RE.fullmatch(raw):
        raise ValueError(
            "insight_output id must match [a-z0-9][a-z0-9-]{0,63}"
        )
    return raw


def _parse_rules(raw: Any, warnings: list[str]) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise TypeError("insight_output rules must be a list of strings")
    if len(raw) > _RULES_MAX:
        raise ValueError(f"insight_output rules must be 0-{_RULES_MAX} strings")
    rules: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("insight_output rules must be non-empty strings")
        text, rule_warnings = _truncate_words(
            item.strip(),
            soft=_TEXT_SOFT_WORDS,
            hard=_TEXT_HARD_WORDS,
            label="insight_output.rules",
        )
        warnings.extend(rule_warnings)
        rules.append(text)
    return tuple(rules)


def _parse_text_schema(raw: Any) -> tuple[str, int, list[str]]:
    if not isinstance(raw, dict):
        raise TypeError("insight_output text must be a dict")
    if raw.get("type") != "string":
        raise ValueError("insight_output text.type must be string")
    description = raw.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(
            "insight_output text requires non-empty description (type-only is not enough)"
        )
    max_chars = _require_int(
        raw.get("max_chars"),
        label="text.max_chars",
        default=_TEXT_MAX_CHARS_DEFAULT,
        low=_TEXT_MAX_CHARS_MIN,
        high=_TEXT_MAX_CHARS_MAX,
    )
    text, warnings = _truncate_words(
        description.strip(),
        soft=_TEXT_SOFT_WORDS,
        hard=_TEXT_HARD_WORDS,
        label="insight_output.text.description",
    )
    return text, max_chars, warnings


def _parse_items_schema(
    raw: Any,
    warnings: list[str],
) -> tuple[str, int, int, bool, tuple[InsightField, ...]]:
    if not isinstance(raw, dict):
        raise TypeError("insight_output items must be a dict")
    if raw.get("type") != "array":
        raise ValueError("insight_output items.type must be array")
    description = raw.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(
            "insight_output items requires non-empty description (type-only is not enough)"
        )
    description, desc_warnings = _truncate_words(
        description.strip(),
        soft=_TEXT_SOFT_WORDS,
        hard=_TEXT_HARD_WORDS,
        label="insight_output.items.description",
    )
    warnings.extend(desc_warnings)
    min_items = _require_int(
        raw.get("min_items"),
        label="items.min_items",
        default=_MIN_ITEMS_DEFAULT,
        low=0,
        high=_MAX_ITEMS_HARD,
    )
    max_items = _require_int(
        raw.get("max_items"),
        label="items.max_items",
        default=_MAX_ITEMS_DEFAULT,
        low=0,
        high=_MAX_ITEMS_HARD,
    )
    if min_items > max_items:
        raise ValueError("insight_output items.min_items must be <= items.max_items")
    if max_items > _MAX_ITEMS_SOFT:
        warnings.append(
            f"insight_output.max_items over soft budget ({max_items} > {_MAX_ITEMS_SOFT})"
        )
    inner = raw.get("items")
    if not isinstance(inner, dict):
        raise TypeError("insight_output items.items must be a dict")
    if inner.get("type") != "object":
        raise ValueError("insight_output items.items.type must be object")
    fields_raw = inner.get("fields")
    if not isinstance(fields_raw, dict):
        raise TypeError("insight_output items.items.fields must be a dict")
    if not fields_raw or len(fields_raw) > _FIELDS_HARD:
        raise ValueError(
            f"insight_output items require 1-{_FIELDS_HARD} fields, got {len(fields_raw)}"
        )
    if len(fields_raw) > _FIELDS_SOFT:
        warnings.append(
            f"insight_output.fields over soft budget ({len(fields_raw)} > {_FIELDS_SOFT})"
        )
    additional = inner.get("additional_properties", raw.get("additional_properties", False))
    if not isinstance(additional, bool):
        raise ValueError("insight_output additional_properties must be a boolean")
    required_names = _required_names(inner.get("required"), set(fields_raw))
    fields = tuple(
        _parse_field(
            str(name),
            spec,
            required=str(name) in required_names,
            warnings=warnings,
        )
        for name, spec in fields_raw.items()
    )
    return description, min_items, max_items, additional, fields


def _required_names(raw: Any, field_names: set[str]) -> frozenset[str]:
    """``items.required`` is the only required-name set. Omitted means none."""
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ValueError("insight_output items.required must be a list of field names")
    unknown = [item for item in raw if item not in field_names]
    if unknown:
        raise ValueError(
            f"insight_output items.required names unknown field {unknown[0]!r}"
        )
    return frozenset(raw)


def _parse_field(
    name: str,
    spec: Any,
    *,
    required: bool,
    warnings: list[str],
) -> InsightField:
    if not _FIELD_NAME_RE.fullmatch(name):
        raise ValueError(f"insight_output field name {name!r} is invalid")
    if name in _RESERVED_FIELDS:
        raise ValueError(f"insight_output field name {name!r} is reserved")
    if not isinstance(spec, dict):
        raise ValueError(
            f"insight_output field {name!r} must be {{type, description}} object"
        )
    if "required" in spec:
        raise ValueError(
            f"insight_output field {name!r} required is not a field flag; "
            "list the name in items.required"
        )
    for banned in _BANNED_FIELD_KEYS:
        if banned in spec:
            raise ValueError(f"insight_output field {name!r} rejects {banned}")
    if "type" not in spec:
        raise ValueError(f"insight_output field {name!r} missing type")
    description = spec.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(
            f"insight_output field {name!r} requires non-empty description "
            f"(type-only is not enough)"
        )
    description, desc_warnings = _truncate_words(
        description.strip(),
        soft=_TEXT_SOFT_WORDS,
        hard=_TEXT_HARD_WORDS,
        label=f"insight_output.field.{name}.description",
    )
    warnings.extend(desc_warnings)
    type_name, nullable = _parse_type(spec.get("type"), name)
    max_chars = _FIELD_MAX_CHARS_DEFAULT
    if "max_chars" in spec:
        max_chars = _require_int(
            spec.get("max_chars"),
            label=f"field {name!r} max_chars",
            default=_FIELD_MAX_CHARS_DEFAULT,
            low=1,
            high=_FIELD_MAX_CHARS_MAX,
        )
    enum = _parse_enum(spec.get("enum"), name) if "enum" in spec else ()
    if enum and type_name != "string":
        raise ValueError(f"insight_output field {name!r} enum is only allowed on string")
    return InsightField(
        name=name,
        type_name=type_name,
        nullable=nullable,
        description=description,
        required=required,
        max_chars=max_chars,
        enum=enum,
    )


def _parse_type(raw: Any, name: str) -> tuple[str, bool]:
    if isinstance(raw, str):
        if raw in {"object", "array"}:
            raise ValueError(f"insight_output field {name!r} rejects type {raw}")
        if raw not in _SCALAR_TYPES:
            raise ValueError(f"insight_output field {name!r} type {raw!r} is not allowed")
        return raw, False
    if isinstance(raw, list):
        if len(raw) != 2 or any(not isinstance(item, str) for item in raw):
            raise ValueError(
                f"insight_output field {name!r} type union must be two members including null"
            )
        members = [str(item) for item in raw]
        if "null" not in members:
            raise ValueError(
                f"insight_output field {name!r} type union must include null"
            )
        others = [item for item in members if item != "null"]
        if len(others) != 1 or others[0] not in _SCALAR_TYPES:
            raise ValueError(
                f"insight_output field {name!r} type union must be a scalar or null"
            )
        return others[0], True
    raise ValueError(f"insight_output field {name!r} type is invalid")


def _parse_enum(raw: Any, name: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not (1 <= len(raw) <= _ENUM_MAX):
        raise ValueError(f"insight_output field {name!r} enum must be 1-{_ENUM_MAX} strings")
    values: list[str] = []
    for item in raw:
        if not isinstance(item, str) or len(item) > _ENUM_VALUE_MAX:
            raise ValueError(
                f"insight_output field {name!r} enum values must be strings "
                f"of at most {_ENUM_VALUE_MAX} characters"
            )
        values.append(item)
    return tuple(values)


def _require_int(value: Any, *, label: str, default: int, low: int, high: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"insight_output {label} must be an integer")
    if value < low or value > high:
        raise ValueError(f"insight_output {label} must be {low}-{high}")
    return value


def _truncate_words(text: str, *, soft: int, hard: int, label: str) -> tuple[str, list[str]]:
    words = text.split()
    count = len(words)
    if count > hard:
        return " ".join(words[:hard]), [f"{label} truncated hard {count} → {hard} words"]
    if count > soft:
        return text, [f"{label} over soft budget ({count} > {soft} words)"]
    return text, []


def _shape_example(fields: tuple[InsightField, ...]) -> str:
    row: dict[str, Any] = {}
    for field in fields:
        row[field.name] = None if field.nullable else "..."
    return json.dumps({"text": "...", "items": [row]}, separators=(",", ":"), ensure_ascii=False)


def _strip_one_fence(text: str) -> str:
    stripped = text.strip()
    match = _FENCE_RE.match(stripped)
    if not match:
        return stripped
    return match.group(1).strip()


def _loads_object(text: str) -> tuple[dict[str, Any] | None, tuple[str, ...], str | None]:
    try:
        loaded = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        loaded = None
    if isinstance(loaded, dict):
        return loaded, tuple(str(key) for key in loaded), None
    scanned = _first_balanced_object(text)
    if scanned is None:
        if loaded is not None:
            return None, (), "insight_output JSON must be an object"
        return None, (), "insight_output JSON parse failed"
    try:
        loaded = json.loads(scanned)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None, (), "insight_output JSON parse failed"
    if not isinstance(loaded, dict):
        return None, (), "insight_output JSON must be an object"
    return loaded, tuple(str(key) for key in loaded), None


def _first_balanced_object(text: str) -> str | None:
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def _convert_row(
    row: Mapping[str, Any],
    *,
    known: Mapping[str, InsightField],
    additional_properties: bool,
    on_error: str,
    extra_names: list[str],
    seen_extra: set[str],
) -> tuple[dict[str, Any] | None, bool, bool, list[str]]:
    built: dict[str, Any] = {}
    errors: list[str] = []
    failed = False
    for key, value in row.items():
        field = known.get(str(key))
        if field is None:
            if additional_properties:
                built[str(key)] = value
            elif str(key) not in seen_extra:
                seen_extra.add(str(key))
                extra_names.append(str(key))
            continue
        action, converted = _convert_value(field, value, on_error=on_error)
        if action == "keep":
            built[field.name] = converted
            continue
        if action == "omit":
            continue
        if action == "fail":
            errors.append(f"insight_output field {field.name!r} type mismatch")
            return None, True, True, errors
        return None, True, failed, errors
    for field in known.values():
        if field.required and field.name not in row:
            return None, True, failed, errors
        if field.name in row and field.name not in built and field.required:
            return None, True, failed, errors
    return built, False, failed, errors


def _convert_value(field: InsightField, value: Any, *, on_error: str) -> tuple[str, Any]:
    if value is None:
        if field.nullable:
            return "keep", None
        return _bad_value(field, on_error=on_error), None
    if field.type_name == "string":
        if not isinstance(value, str):
            return _bad_value(field, on_error=on_error), None
        text = value.strip()
        if field.required and text == "":
            return _bad_value(field, on_error=on_error), None
        if len(text) > field.max_chars:
            text = text[: field.max_chars]
        if field.enum and text not in field.enum:
            return _bad_value(field, on_error=on_error), None
        return "keep", text
    if field.type_name == "boolean":
        if not isinstance(value, bool):
            return _bad_value(field, on_error=on_error), None
        return "keep", value
    if field.type_name == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return _bad_value(field, on_error=on_error), None
        return "keep", value
    if field.type_name == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return _bad_value(field, on_error=on_error), None
        return "keep", value
    return _bad_value(field, on_error=on_error), None


def _bad_value(field: InsightField, *, on_error: str) -> str:
    if on_error == "fail":
        return "fail"
    if field.required:
        return "drop_row"
    return "omit"
