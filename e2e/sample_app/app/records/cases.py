"""Reads the contract's fake-PHI cases and makes the exception each one describes."""

import json
from functools import lru_cache
from types import SimpleNamespace
from typing import Any

from django.conf import settings
from django.http import HttpRequest
from django.utils.module_loading import import_string

CASE_HEADER = "X-Sample-Case"
Simulate = dict[str, Any]


def requested(request: HttpRequest) -> Simulate | None:
    """What the request's case should simulate, or None for an ordinary request."""
    name = request.headers.get(CASE_HEADER)
    return _load()[name] if name else None


def error(spec: dict[str, Any]) -> BaseException:
    """The exception with its text, notes and cause. The caller raises it, in the file that should."""
    name = spec["type"]
    made = import_string(name if "." in name else f"builtins.{name}")(*spec["args"])
    for note in spec.get("notes", []):
        made.add_note(note)
    if "cause" in spec:
        made.__cause__ = error(spec["cause"])
    return made


def source_file(simulate: Simulate) -> str:
    """The file that should fail, relative to the project if it is inside it."""
    return simulate["source_file"].removeprefix(f"{settings.BASE_DIR}/")


def for_task_file(file: str) -> Simulate:
    """The one Celery case that fails in this file."""
    [simulate] = [each for each in _load().values() if "celery" in each and each["source_file"] == file]
    return simulate


def user_of(simulate: Simulate | None) -> SimpleNamespace:
    """A stand-in for a logged-in user: this app has no database to keep one in."""
    return SimpleNamespace(**(simulate or {}).get("request", {}).get("user", {}))


def arrived_whole(request: HttpRequest, simulate: Simulate) -> bool:
    """Whether the request really holds the case's body, headers, cookies, query and user."""
    expected = simulate.get("request", {})
    return (request.POST.dict() == expected.get("body", {})
            and all(request.headers.get(name) == value for name, value in expected.get("headers", {}).items())
            and request.COOKIES == expected.get("cookies", {})
            and request.META["QUERY_STRING"] == expected.get("query", "")
            and has_its_user(request, simulate))


def has_its_user(request: HttpRequest, simulate: Simulate) -> bool:
    """Whether `request.user` holds the case's user details now."""
    return vars(request.user) == simulate.get("request", {}).get("user", {})


@lru_cache(maxsize=1)
def _load() -> dict[str, Simulate]:
    cases = json.loads(settings.CASES_FILE.read_text(encoding="utf-8"))["inputs"]
    return {case["name"]: case["simulate"] for case in cases}
