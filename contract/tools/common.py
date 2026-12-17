"""Shared pieces for the fixture generators.

The committed fixtures are the source of truth. These scripts exist so the fixtures
can be rebuilt and reviewed. All names, numbers and addresses are fake.
"""

import json
import sys
from pathlib import Path
from typing import Any

Json = dict[str, Any]

DEFAULT_TARGET = Path(__file__).resolve().parents[1] / "v1" / "fixtures"


def frame(file: str, function: str, line: int | None, in_app: bool = True) -> Json:
    return {"file": file, "function": function, "line": line, "in_app": in_app}


BASE_REPORT: Json = {
    "app": "sample-app",
    "environment": "production",
    "error_type": "ValueError",
    "event_id": "3f2b8c1e-5d47-4a9b-8e60-1c7d9f0a2b34",
    "task": None,
    "route": "/invoices/<id>/",
    "timestamp": "2026-01-15T09:30:00.125Z",
    "frames": [
        frame("billing/services.py", "calculate_total", 88),
        frame("billing/views.py", "invoice_detail", 41),
        frame("django/core/handlers/base.py", "_get_response", 197, in_app=False),
    ],
}


def report(**changes: Any) -> Json:
    """The base report with some top-level fields replaced or added."""
    return {**BASE_REPORT, **changes}


def without(source: Json, *names: str) -> Json:
    return {key: value for key, value in source.items() if key not in names}


def pretty(value: Any) -> bytes:
    return (json.dumps(value, indent=2) + "\n").encode("ascii")


def write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def target_from_args() -> Path:
    """Where to write: the committed fixtures, or a folder given on the command line."""
    return Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_TARGET
