"""Sends the contract's fake-PHI cases to the sample app, and reads back what the tracker stored."""

import http.client
import json
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any

import psycopg
from log_checks import SAMPLE_APP
from scan import FIXTURES
from stack import REQUEST_SECONDS, Stack

CASE_HEADER = "X-Sample-Case"
# The logging cases have no request of their own, so they go to a page that logs.
LOGGING_ROUTE = "/imports/nightly/"
# The page that hands a case to the worker instead of failing itself.
QUEUE_ROUTE = "/tasks/"
# Reports arrive in the background. A catcher retry alone can take about 5 seconds.
ARRIVAL_SECONDS = 15
# After the last expected event, or when none is expected: long enough for one more to show up.
SETTLE_SECONDS = 1.5
CASES: dict[str, dict[str, Any]] = {
    case["name"]: case
    for case in json.loads((FIXTURES / "fake_phi/catcher_inputs.json").read_text(encoding="utf-8"))["inputs"]}
CELERY_CASES = {name: case for name, case in CASES.items() if "celery" in case["simulate"]}
WEB_CASES = {name: case for name, case in CASES.items() if name not in CELERY_CASES}
PROBE = """
import socket, sys
try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2).close()
except OSError:
    print("unreachable")
else:
    print("reachable")
"""


@dataclass(frozen=True)
class Event:
    id: int
    error_type: str
    environment: str
    route: str | None
    task: str | None
    frames: list[dict[str, Any]]


def send(stack: Stack, name: str, *, without: str | None = None, page: str = LOGGING_ROUTE) -> int:
    """Makes the case's request to sample-web, with everything the case says it carries.

    `without` leaves one part out, such as "cookies", which the app must notice. A case with no
    request of its own goes to `page`.
    """
    simulated = CASES[name]["simulate"].get("request", {"path": page})
    request = {part: value for part, value in simulated.items() if part != without}
    path = request["path"] + (f"?{request['query']}" if "query" in request else "")
    headers = {CASE_HEADER: name, **request.get("headers", {})}
    if "cookies" in request:
        headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in request["cookies"].items())
    body = None
    if "body" in request:
        body = urllib.parse.urlencode(request["body"])
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    connection = http.client.HTTPConnection(*stack.address("sample-web", 8000), timeout=REQUEST_SECONDS)
    try:
        connection.request("POST" if body else "GET", path, body, headers)
        answer = connection.getresponse()
        answer.read()
        return answer.status
    finally:
        connection.close()


def reaches(stack: Stack, source: str, host: str, port: int) -> bool:
    """Whether a program inside `source` can connect to `host`."""
    answer = stack.execute(source, "python", "-c", PROBE, host, str(port)).strip()
    if answer not in ("reachable", "unreachable"):
        raise ValueError("the probe gave no answer")
    return answer == "reachable"


def last_event_id(stack: Stack) -> int:
    with stack.admin() as admin:
        return admin.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]


def events_after(stack: Stack, event_id: int, *, expected: int) -> list[Event]:
    """The sample app's events since `event_id`. Waits for `expected`, then a little for extras."""
    deadline = time.monotonic() + ARRIVAL_SECONDS
    # One connection for the whole wait. Autocommit, so each query sees what has arrived by then.
    with stack.admin() as admin:
        admin.autocommit = True
        while len(_events(admin, event_id)) < expected and time.monotonic() < deadline:
            time.sleep(0.1)
        time.sleep(SETTLE_SECONDS)
        return _events(admin, event_id)


def _events(admin: psycopg.Connection, event_id: int) -> list[Event]:
    rows = admin.execute("""SELECT e.id, i.error_type, e.environment, e.route, e.task, e.frames FROM events e
                              JOIN apps a ON a.id = e.app_id JOIN issues i ON i.id = e.issue_id
                             WHERE a.name = %s AND e.id > %s ORDER BY e.id""", [SAMPLE_APP, event_id]).fetchall()
    return [Event(*row) for row in rows]
