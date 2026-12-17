"""Builds a v1 report from captured values: allowlist, then scrub, then truncate."""

import json
from collections.abc import Sequence
from dataclasses import dataclass

from ._contract import PROTOCOL, Json, clean, clean_line
from .paths import Roots, locate
from .routes import clean_route

_MAX_FRAMES: int = PROTOCOL["max_frames"]
_FINGERPRINT_FRAMES: int = PROTOCOL["fingerprint"]["max_frames"]

RawFrame = tuple[str, str, int | None]


@dataclass(frozen=True)
class Captured:
    """Everything kept from an error. Text and numbers only, so no patient data can tag along."""

    error_type: str
    route: str | None
    task: str | None
    event_id: str
    timestamp: str
    frames: tuple[RawFrame, ...]
    """(absolute path, function, line), crash first."""


def build_report(captured: Captured, app: str, environment: str, roots: Roots) -> Json:
    report = scrub(
        {
            "app": app,
            "environment": environment,
            "error_type": captured.error_type,
            "event_id": captured.event_id,
            "task": captured.task,
            "route": None if captured.task is not None else clean_route(captured.route),
            "timestamp": captured.timestamp,
            "frames": _relative_frames(captured.frames, roots),
        }
    )
    return {**report, "frames": truncate(report["frames"])}


def encode(report: Json) -> bytes | None:
    """The request body, or None if it is over the contract's size limit."""
    body = json.dumps(report, separators=(",", ":")).encode("ascii")
    return body if len(body) <= PROTOCOL["max_body_bytes"] else None


def scrub(report: Json) -> Json:
    """Replace every value that is malformed or looks like patient data."""
    top_level = {
        field: clean(field, report[field])
        for field in ("error_type", "task", "route")
        if report.get(field) is not None
    }
    # Recursion repeats the same few frames many times, so each is checked only once.
    pairs = {(frame["file"], frame["function"]) for frame in report["frames"]}
    cleaned = {
        (file, function): {"file": clean("file", file), "function": clean("function", function)}
        for file, function in pairs
    }
    frames = [{**f, **cleaned[f["file"], f["function"]]} for f in report["frames"]]
    return {**report, **top_level, "frames": frames}


def truncate(frames: Sequence[Json]) -> list[Json]:
    """Keep the fingerprint's frames, then those nearest the crash, in the original order."""
    if len(frames) <= _MAX_FRAMES:
        return list(frames)
    any_in_app = any(frame["in_app"] for frame in frames)
    first_seen: dict[tuple[str, str], int] = {}
    for index, frame in enumerate(frames):
        if frame["in_app"] or not any_in_app:
            first_seen.setdefault((frame["file"], frame["function"]), index)
    needed = list(first_seen.values())[:_FINGERPRINT_FRAMES]
    others = (index for index in range(len(frames)) if index not in needed)
    nearest = [index for index, _ in zip(others, range(_MAX_FRAMES - len(needed)))]
    return [frames[index] for index in sorted(needed + nearest)]


def _relative_frames(raw_frames: Sequence[RawFrame], roots: Roots) -> list[Json]:
    located = {path: locate(path, roots) for path in {raw[0] for raw in raw_frames}}
    return [
        {
            "file": located[path][0],
            "function": function,
            "line": clean_line(line),
            "in_app": located[path][1],
        }
        for path, function, line in raw_frames
    ]
