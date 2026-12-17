"""Loads the v1 contract files and applies their rules to a payload.

This is test support only. The real catcher and receiver are built in steps 2 and 4
and are checked against the same files.
"""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

Json = dict[str, Any]

V1 = Path(__file__).resolve().parents[1] / "v1"
FIXTURES = V1 / "fixtures"
PAYLOAD_FOLDERS = ("good", "bad", "oversized", "fake_phi/receiver")


class InvalidJson(ValueError):
    """The body is not acceptable JSON. Carries no detail, so nothing can be echoed."""


def load(relative_path: str) -> Json:
    return json.loads((V1 / relative_path).read_text(encoding="utf-8"))


def validator() -> Draft202012Validator:
    return Draft202012Validator(load("report.schema.json"))


def _unique_keys(pairs: list[tuple[str, Any]]) -> Json:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _reject_constant(_name: str) -> None:
    raise ValueError("NaN and Infinity are not JSON")


def _reject_float(_text: str) -> None:
    raise ValueError("no contract field holds a decimal number")


def _depth(value: Any) -> int:
    """Levels of nesting. A lone object or list is 1."""
    depth, level = 0, [value]
    while level:
        containers = [item for item in level if isinstance(item, (dict, list))]
        depth += bool(containers)
        level = [
            child
            for item in containers
            for child in (item.values() if isinstance(item, dict) else item)
        ]
    return depth


def parse_strict(raw: bytes, max_depth: int) -> Any:
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
            parse_float=_reject_float,
        )
    except (ValueError, RecursionError):
        raise InvalidJson from None
    if _depth(value) > max_depth:
        raise InvalidJson
    return value


def is_real_time(timestamp: str) -> bool:
    try:
        datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return False
    return True


def outcome(
    raw: bytes, key: Json, protocol: Json, report_validator: Draft202012Validator
) -> tuple[int, str | None]:
    """Return (status, code) for a body sent with a valid key and correct headers."""
    if len(raw) > protocol["max_body_bytes"]:
        return 413, "report_too_large"
    try:
        report = parse_strict(raw, protocol["max_json_depth"])
    except InvalidJson:
        return 400, "invalid_json"
    if not report_validator.is_valid(report) or not is_real_time(report["timestamp"]):
        return 400, "invalid_report"
    if (report["app"], report["environment"]) != (key["app"], key["environment"]):
        return 400, "app_mismatch"
    return 202, None


def scrub_changes(report: Json, scrub: Json) -> Json:
    """Return {JSON pointer: replacement} for every value the scrub rules would change."""
    values = [
        (f"/{name}", name, report.get(name)) for name in ("error_type", "task", "route")
    ] + [
        (f"/frames/{index}/{name}", name, frame[name])
        for index, frame in enumerate(report["frames"])
        for name in ("file", "function")
    ]
    return {
        pointer: scrub["placeholders"][field]
        for pointer, field, value in values
        if value is not None
        and any(
            field in rule["fields"] and re.search(rule["pattern"], value)
            for rule in scrub["rules"]
        )
    }


def hash_input(error_type: str, frames: list[Json], rules: Json) -> str:
    """The text the fingerprint hashes, following the README."""
    in_app = [frame for frame in frames if frame["in_app"]]
    mode = "in_app" if in_app else "all" if frames else "none"
    pairs = dict.fromkeys((frame["file"], frame["function"]) for frame in in_app or frames)
    top = [list(pair) for pair in pairs][: rules["max_frames"]]
    return json.dumps([mode, error_type, top], separators=(",", ":"))


def expand(frame_runs: list[Json]) -> list[Json]:
    """Expand [{"repeat": n, "frames": [...]}] into a flat list of frames."""
    return [frame for run in frame_runs for _ in range(run["repeat"]) for frame in run["frames"]]
