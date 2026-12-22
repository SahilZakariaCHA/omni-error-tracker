"""The v1 contract as the receiver applies it: strict JSON, the schema, scrubbing and the fingerprint.

Pure: no database, no settings, no logging. Every limit, pattern and placeholder is read from
the contract files (contract/v1), never retyped here. Nothing raised from this module carries a
submitted value, a field name or a validator message.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
REPORT_FIELDS = ("error_type", "task", "route")
FRAME_FIELDS = ("file", "function")
BYTE_ORDER_MARK = b"\xef\xbb\xbf"


class InvalidJson(ValueError):
    """The body isn't strict JSON. Deliberately carries no detail, so nothing can be echoed."""


@dataclass(frozen=True)
class ScrubRule:
    fields: frozenset[str]
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class Contract:
    protocol: dict[str, Any]
    validator: Draft202012Validator
    rules: tuple[ScrubRule, ...]

    @property
    def max_body_bytes(self) -> int:
        return self.protocol["max_body_bytes"]

    @property
    def max_json_depth(self) -> int:
        return self.protocol["max_json_depth"]

    @property
    def placeholders(self) -> dict[str, str | None]:
        return self.protocol["scrub"]["placeholders"]

    # Checks 6 and 7.

    def parse(self, raw: bytes) -> Any:
        """Strict JSON (contract README): UTF-8 without a BOM, no duplicate keys, no NaN or
        Infinity, no decimal point or exponent, at most max_json_depth levels."""
        if raw.startswith(BYTE_ORDER_MARK):
            raise InvalidJson
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys,
                               parse_constant=_refuse, parse_float=_refuse)
        except (ValueError, RecursionError):
            raise InvalidJson from None
        if not _within_depth_and_encodable(value, self.max_json_depth):
            raise InvalidJson
        return value

    def is_valid(self, report: Any) -> bool:
        """The schema, then a real date (30 February passes the schema's pattern)."""
        return self.validator.is_valid(report) and _is_real_time(report["timestamp"])

    # Check 9: the receiver's own scrub, then the fingerprint.

    def scrub(self, report: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """A new, scrubbed report, and whether anything changed. The given report is left alone.

        A value already equal to its placeholder doesn't count as a change.
        """
        changed = False

        def clean(field: str, value: str | None) -> str | None:
            nonlocal changed
            if value is None or not self._matches(field, value):
                return value
            placeholder = self.placeholders[field]
            changed = changed or value != placeholder
            return placeholder

        scrubbed = {**report, **{field: clean(field, report.get(field)) for field in REPORT_FIELDS
                                 if field in report}}
        scrubbed["frames"] = [{**frame, **{field: clean(field, frame[field]) for field in FRAME_FIELDS}}
                              for frame in report["frames"]]
        return scrubbed, changed

    def hash_input(self, report: dict[str, Any]) -> str:
        """The compact JSON the fingerprint hashes (contract README, Fingerprint, steps 1-4)."""
        rules = self.protocol["fingerprint"]
        frames = report["frames"]
        in_app = [frame for frame in frames if frame["in_app"]]
        mode = "in_app" if in_app else "all" if frames else "none"
        pairs = dict.fromkeys(tuple(frame[field] for field in rules["frame_fields"]) for frame in in_app or frames)
        top = [list(pair) for pair in pairs][: rules["max_frames"]]
        return json.dumps([mode, report["error_type"], top], separators=(",", ":"), ensure_ascii=False)

    def fingerprint(self, report: dict[str, Any]) -> str:
        rules = self.protocol["fingerprint"]
        digest = hashlib.new(rules["algorithm"], self.hash_input(report).encode("utf-8")).hexdigest()
        return rules["prefix"] + digest

    def _matches(self, field: str, value: str) -> bool:
        return any(field in rule.fields and rule.pattern.search(value) for rule in self.rules)


def load(directory: Path | str) -> Contract:
    """Reads protocol.json and report.schema.json from a contract folder (contract/v1)."""
    folder = Path(directory)
    protocol = json.loads((folder / "protocol.json").read_text(encoding="utf-8"))
    schema = json.loads((folder / "report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    rules = tuple(ScrubRule(frozenset(rule["fields"]), re.compile(rule["pattern"]))
                  for rule in protocol["scrub"]["rules"])
    return Contract(protocol=protocol, validator=Draft202012Validator(schema), rules=rules)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _refuse(_text: str) -> None:
    raise ValueError


def _within_depth_and_encodable(value: Any, max_depth: int) -> bool:
    """Walks level by level (no recursion). The report object itself is level 1.

    Also refuses lone surrogates (from \\ud800 escapes), which aren't text and can't be stored.
    """
    depth, level = 0, [value]
    while level:
        containers = [item for item in level if isinstance(item, (dict, list))]
        if not containers:
            break
        depth += 1
        if depth > max_depth:
            return False
        level = []
        for item in containers:
            children = list(item.values()) if isinstance(item, dict) else item
            texts = [*item.keys()] if isinstance(item, dict) else []
            texts += [child for child in children if isinstance(child, str)]
            if not all(_encodable(text) for text in texts):
                return False
            level.extend(children)
    return not isinstance(value, str) or _encodable(value)


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_real_time(timestamp: str) -> bool:
    try:
        datetime.strptime(timestamp, TIMESTAMP_FORMAT)
    except ValueError:
        return False
    return True
