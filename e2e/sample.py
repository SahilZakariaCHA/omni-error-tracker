"""Sends the contract's fake-PHI cases to the sample app, and reads back what the tracker stored."""

import http.client
import json
import time
import urllib.parse
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from log_checks import SAMPLE_APP, app_reports, parse
from scan import FIXTURES
from stack import REQUEST_SECONDS, Stack, StackError

CASE_HEADER = "X-Sample-Case"
# The logging cases have no request of their own, so they go to a page that logs.
LOGGING_ROUTE = "/imports/nightly/"
# The page that hands a case to the worker instead of failing itself.
QUEUE_ROUTE = "/tasks/"
# The process that answered (the sample app's case_middleware).
PROCESS_HEADER = "X-Sample-Process"
# Has the app take the user's details off the request just before the view.
WITHOUT_USER_HEADER = "X-Sample-Without-User"
# Reports arrive in the background. A catcher retry alone can take about 5 seconds.
ARRIVAL_SECONDS = 15
# Each sample app runs two processes, each with a catcher of its own. It must match `--workers` in
# sample_app/Dockerfile and `--concurrency` in compose.yaml.
PROCESSES = 2
# After the last expected event, or when none is expected: long enough for one more to show up.
SETTLE_SECONDS = 1.5
CASES: dict[str, dict[str, Any]] = {
    case["name"]: case
    for case in json.loads((FIXTURES / "fake_phi/catcher_inputs.json").read_text(encoding="utf-8"))["inputs"]}
CELERY_CASES = {name: case for name, case in CASES.items() if "celery" in case["simulate"]}
WEB_CASES = {name: case for name, case in CASES.items() if name not in CELERY_CASES}
# Where the sample app is in its container, under the fake home folder, and its source here.
SAMPLE_ROOT = "/home/jane.testpatient/app"
PLANTS = Path(__file__).parent / "sample_app/app/records/plants.py"
FORM = "application/x-www-form-urlencoded"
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
class Answer:
    status: int
    process: str | None
    # From connecting until the whole answer was read.
    seconds: float
    sent: datetime


@dataclass(frozen=True)
class Event:
    id: int
    issue: int
    error_type: str
    environment: str
    route: str | None
    task: str | None
    frames: list[dict[str, Any]]


def send(stack: Stack, name: str, *, without: str | None = None, page: str = LOGGING_ROUTE,
         path: str | None = None) -> int:
    """Makes the case's request to sample-web, with everything the case says it carries.

    `without` leaves one part out, such as "cookies", which the app must notice. A case with no
    request of its own goes to `page`. `path` replaces the case's own path.
    """
    simulated = CASES[name]["simulate"].get("request", {"path": page})
    request = {part: value for part, value in simulated.items() if part != without}
    target = (path or request["path"]) + (f"?{request['query']}" if "query" in request else "")
    headers = {CASE_HEADER: name, **request.get("headers", {})}
    if without == "user":
        headers[WITHOUT_USER_HEADER] = "1"
    if "cookies" in request:
        headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in request["cookies"].items())
    body = None
    if "body" in request:
        body = urllib.parse.urlencode(request["body"])
        headers["Content-Type"] = FORM
    return _request(stack, "POST" if body else "GET", target, body, headers).status


def fail(stack: Stack, kind: str) -> Answer:
    """Has sample-web fail in one of the ways records/faults.py lists. It answers 404 to any other."""
    return _request(stack, "GET", f"/faults/{kind}/")


def visit(stack: Stack, path: str, *, times: int = 1, address: tuple[str, int] | None = None) -> list[Answer]:
    """The same ordinary request, with no case, `times` times at once. sample-web's address is looked
    up first, unless given: that runs a Docker command, which would otherwise set the requests apart."""
    address = address or stack.address("sample-web", 8000)
    with ThreadPoolExecutor(max_workers=times) as pool:
        return list(pool.map(lambda _: _request(stack, "GET", path, address=address), range(times)))


def queue(stack: Stack, task: str) -> int:
    """Has sample-web queue one of the tasks records/tasks.py lists by name. It answers 404 to any other."""
    [answer] = visit(stack, f"/tasks/{task}/")
    return answer.status


def log_planted(stack: Stack, service: str, *, message: str, exception: str) -> None:
    """Has a running sample app log this text through the catcher's logger, with a traceback."""
    body = urllib.parse.urlencode({"message": message, "exception": exception})
    answer = _request(stack, "POST", f"/plant/{service}/", body, {"Content-Type": FORM})
    if answer.status != 200:
        raise StackError(f"sample-web answered {answer.status} to a planted log line")


def planted_source_line() -> int:
    """The line in records/plants.py that raises, so the one its traceback names."""
    [number] = [number for number, line in enumerate(PLANTS.read_text(encoding="utf-8").splitlines(), start=1)
                if line.strip().startswith("raise ")]
    return number


def _request(stack: Stack, method: str, target: str, body: str | None = None,
             headers: Mapping[str, str] | None = None, *, address: tuple[str, int] | None = None) -> Answer:
    connection = http.client.HTTPConnection(*(address or stack.address("sample-web", 8000)), timeout=REQUEST_SECONDS)
    started, sent = time.monotonic(), datetime.now(UTC)
    try:
        connection.request(method, target, body, headers or {})
        answer = connection.getresponse()
        answer.read()
        return Answer(answer.status, answer.getheader(PROCESS_HEADER), time.monotonic() - started, sent)
    finally:
        connection.close()


def reaches(stack: Stack, source: str, host: str, port: int) -> bool:
    """Whether a program inside `source` can connect to `host`."""
    answer = stack.execute(source, "python", "-c", PROBE, host, str(port)).strip()
    if answer not in ("reachable", "unreachable"):
        raise ValueError("the probe gave no answer")
    return answer == "reachable"


def requests_logged(stack: Stack) -> int:
    """How many requests from the sample app the receiver has logged, whatever it answered.

    The receiver stores a repeated report once, so only this shows that one was sent twice.
    """
    return len(app_reports(parse(stack.log("receiver", "--timestamps")), SAMPLE_APP))


def last_event_id(stack: Stack) -> int:
    with stack.admin() as admin:
        return admin.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]


def issue_counts(stack: Stack, app: str = SAMPLE_APP) -> dict[int, int]:
    """Each of the app's issues with its count, which must also be the number of its events."""
    with stack.admin() as admin:
        rows = admin.execute("""SELECT i.id, i.event_count, count(e.id) FROM issues i JOIN apps a ON a.id = i.app_id
                                  LEFT JOIN events e ON e.issue_id = i.id
                                 WHERE a.name = %s GROUP BY i.id""", [app]).fetchall()
    wrong = [issue for issue, count, events in rows if count != events]
    if wrong:
        raise AssertionError(f"issues whose count isn't their number of events: {wrong}")
    return {issue: count for issue, count, _ in rows}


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
    rows = admin.execute("""SELECT e.id, e.issue_id, i.error_type, e.environment, e.route, e.task, e.frames FROM events e
                              JOIN apps a ON a.id = e.app_id JOIN issues i ON i.id = e.issue_id
                             WHERE a.name = %s AND e.id > %s ORDER BY e.id""", [SAMPLE_APP, event_id]).fetchall()
    return [Event(*row) for row in rows]
