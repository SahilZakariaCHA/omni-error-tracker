"""Limits, formats and scrub rules, read from the shipped contract files."""

import json
import re
from importlib.resources import files
from typing import Any

Json = dict[str, Any]


def _load(name: str) -> Json:
    path = files("omni_error_catcher").joinpath("contract", name)
    return json.loads(path.read_text(encoding="utf-8"))


PROTOCOL = _load("protocol.json")
SCHEMA = _load("report.schema.json")
PLACEHOLDERS: Json = PROTOCOL["scrub"]["placeholders"]
ENVIRONMENTS: tuple[str, ...] = tuple(SCHEMA["properties"]["environment"]["enum"])

_REPORT_FIELDS = SCHEMA["properties"]
_FRAME_FIELDS = SCHEMA["$defs"]["frame"]["properties"]
_LINE = _FRAME_FIELDS["line"]

_FORMATS = {
    name: (rules["maxLength"], re.compile(rules["pattern"]))
    for name, rules in {**_REPORT_FIELDS, **_FRAME_FIELDS}.items()
    if "maxLength" in rules
}
_SCRUB_PATTERNS = {
    field: tuple(
        re.compile(rule["pattern"])
        for rule in PROTOCOL["scrub"]["rules"]
        if field in rule["fields"]
    )
    for field in PLACEHOLDERS
}


def fits(field: str, value: object) -> bool:
    """Whether a value has the format the contract asks of this field."""
    max_length, pattern = _FORMATS[field]
    # Length first, so a huge value never reaches the pattern.
    return isinstance(value, str) and len(value) <= max_length and bool(pattern.search(value))


def clean(field: str, value: object) -> str | None:
    """The value, or the field's placeholder if it is malformed or looks like patient data."""
    if fits(field, value) and not any(p.search(value) for p in _SCRUB_PATTERNS[field]):
        return value
    return PLACEHOLDERS[field]


def clean_line(line: object) -> int | None:
    if isinstance(line, int) and _LINE["minimum"] <= line <= _LINE["maximum"]:
        return line
    return None
