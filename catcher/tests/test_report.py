"""Report building, checked against the contract's own fixtures and validator."""

import json
from typing import Any

import pytest
from contract_files import (
    Json,
    expand,
    hash_input,
    is_real_time,
    load,
    scrub_changes,
    validator,
)
from omni_error_catcher.paths import Roots
from omni_error_catcher.report import Captured, build_report, encode, scrub, truncate

PROTOCOL = load("protocol.json")
ROOTS = Roots(project=("/srv/app",), libraries=("/usr/lib/python3.12",), virtualenv=())
VECTORS = load("fixtures/truncation/vectors.json")["vectors"]
MANIFEST = load("fixtures/manifest.json")["payloads"]
SCRUBBED = [p for p in MANIFEST if p["schema_valid"] and p["status"] == 202]


def captured(**changes: Any) -> Captured:
    base: Json = {
        "error_type": "ValueError",
        "route": "invoices/<int:id>/",
        "task": None,
        "event_id": "3f2b8c1e-5d47-4a9b-8e60-1c7d9f0a2b34",
        "timestamp": "2026-01-15T09:30:00.125Z",
        "frames": (("/srv/app/billing/views.py", "detail", 41),),
    }
    return Captured(**{**base, **changes})


def build(**changes: Any) -> Json:
    return build_report(captured(**changes), "sample-app", "production", ROOTS)


def assert_acceptable(report: Json) -> None:
    body = encode(report)
    assert body is not None
    sent = json.loads(body)
    assert validator().is_valid(sent)
    assert is_real_time(sent["timestamp"])
    assert scrub_changes(sent, PROTOCOL["scrub"]) == {}


def test_builds_a_valid_report() -> None:
    report = build()
    assert report["route"] == "/invoices/<id>/"
    assert report["frames"] == [
        {"file": "billing/views.py", "function": "detail", "line": 41, "in_app": True}
    ]
    assert_acceptable(report)


@pytest.mark.parametrize("vector", VECTORS, ids=lambda v: v["name"])
def test_truncation_vectors(vector: Json) -> None:
    frames = expand(vector["input"])
    result = truncate(frames)
    assert result == expand(vector["expected"])
    rules = PROTOCOL["fingerprint"]
    assert hash_input("E", frames, rules) == hash_input("E", result, rules)


@pytest.mark.parametrize("payload", SCRUBBED, ids=lambda p: p["file"])
def test_scrubs_exactly_what_the_contract_says(payload: Json) -> None:
    before = load(f"fixtures/{payload['file']}")
    after = scrub(before)
    expected = json.loads(json.dumps(before))
    for pointer, value in payload["after_scrub"].items():
        *parents, last = pointer.strip("/").split("/")
        target = expected
        for part in parents:
            target = target[int(part)] if isinstance(target, list) else target[part]
        target[last] = value
    assert after == expected


def test_scrubbing_happens_before_truncation() -> None:
    """Frames that become identical when scrubbed must count once for the fingerprint."""
    secret = tuple((f"/srv/app/x/run_{n}.py", f"f_{n}", 1) for n in range(100_000_000, 100_000_060))
    kept = (("/srv/app/a.py", "a", 1), ("/srv/app/b.py", "b", 2))
    frames = build(frames=secret + kept)["frames"]
    assert len(frames) == 50
    assert [f["file"] for f in frames[-2:]] == ["a.py", "b.py"]


@pytest.mark.parametrize(
    ("changes", "field", "expected"),
    [
        ({"error_type": "bad type: Jane"}, "error_type", "UnknownError"),
        ({"error_type": "x.E" * 100}, "error_type", "UnknownError"),
        ({"error_type": "x.make.<locals>.Broken"}, "error_type", "x.make.<locals>.Broken"),
        ({"task": "a.tasks.send"}, "task", "a.tasks.send"),
        ({"task": "a task (Jane)"}, "task", "UnknownTask"),
        ({"task": "exports.run_000_12_3456"}, "task", "UnknownTask"),
        ({"task": None}, "task", None),
    ],
)
def test_values_that_do_not_fit(changes: Json, field: str, expected: str | None) -> None:
    report = build(**changes)
    assert report[field] == expected
    assert_acceptable(report)


def test_route_is_null_when_a_task_is_set() -> None:
    assert build(task="a.tasks.send")["route"] is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (("/home/jane/x.py", "f", 1), ("<redacted>", "f", 1, False)),
        (("<string>", "<module>", 1), ("<redacted>", "<module>", 1, False)),
        (("/srv/app/a b.py", "f", 1), ("<redacted>", "f", 1, True)),
        (("/srv/app/.venv/bin/x", "f", 1), ("<redacted>", "f", 1, True)),
        (("/srv/app/a.py", "naïve", 1), ("a.py", "<redacted>", 1, True)),
        (("/srv/app/a.py", "f", None), ("a.py", "f", None, True)),
        (("/srv/app/a.py", "f", 0), ("a.py", "f", None, True)),
    ],
)
def test_frames_that_do_not_fit(raw: tuple, expected: tuple) -> None:
    report = build(frames=(raw,))
    assert tuple(report["frames"][0].values()) == expected
    assert_acceptable(report)


def test_empty_stack_is_allowed() -> None:
    assert_acceptable(build(frames=()))


def test_largest_possible_report_is_within_the_limit() -> None:
    frames = tuple((f"/srv/app/{'d' * 190}/{n:03}.py", "f" * 128, 9_999_999) for n in range(80))
    report = build(frames=frames, error_type="E" * 200, task="t" * 200)
    assert len(report["frames"]) == 50
    assert_acceptable(report)


def test_oversized_report_is_not_encoded() -> None:
    assert encode({"x": "a" * PROTOCOL["max_body_bytes"]}) is None
