"""A sample Django app with the catcher installed sends real errors (step 5, phase 3a)."""

import json
from dataclasses import asdict

import pytest
from log_checks import SAMPLE_APP
from sample import LOGGING_ROUTE, WEB_CASES, events_after, last_event_id, send
from scan import Value, find
from stack import Stack

REPORTED = [name for name, case in WEB_CASES.items() if case["expect"]["reported"]]
FULL_STACK = "full_stack_with_a_virtualenv_inside_the_project"
WITH_USER_DETAILS = "request_body_headers_cookies_and_user"
LOGGED = "logged_exception_with_message_and_arguments"
LOGGED_WITHOUT_EXCEPTION = "logged_error_without_an_exception"
# Made up, and only ever printed by the one-off process that logs them.
MESSAGE, TRACEBACK_TEXT = "planted-message", "planted-exception"
LOG_THROUGH = """
import logging, django
django.setup()
try:
    raise ValueError("{exception}")
except ValueError:
    logging.getLogger("{logger}").exception("%s", "{message}")
"""
PROBE = """
import socket, sys
try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2).close()
except OSError:
    print("unreachable")
else:
    print("reachable")
"""


def sample_app_reports(stack: Stack) -> int:
    return sum(f" app={SAMPLE_APP} " in line for line in stack.log("receiver").splitlines())


def log_through(stack: Stack, logger: str) -> str:
    """What the app's own logging setup prints for one logged exception."""
    script = LOG_THROUGH.format(logger=logger, message=MESSAGE, exception=TRACEBACK_TEXT)
    return stack.execute("sample-web", "python", "-c", script)


def reaches(stack: Stack, host: str, port: int) -> bool:
    answer = stack.execute("sample-web", "python", "-c", PROBE, host, str(port)).strip()
    assert answer in ("reachable", "unreachable")
    return answer == "reachable"


def test_every_web_and_logging_case_is_covered() -> None:
    assert len(WEB_CASES) == 13
    assert set(WEB_CASES) - set(REPORTED) == {LOGGED_WITHOUT_EXCEPTION}


@pytest.mark.parametrize("name", REPORTED)
def test_an_error_arrives_once_without_its_fake_phi(stack: Stack, name: str) -> None:
    simulate, expect = WEB_CASES[name]["simulate"], WEB_CASES[name]["expect"]
    logged = "log" in simulate
    before = last_event_id(stack)

    # The view answers 400 instead if the request didn't bring everything the case holds.
    assert send(stack, name) == (200 if logged else 500)

    [event] = events_after(stack, before, expected=1)
    # The fixture's null describes an error logged outside a request. Here a view logs it.
    route = LOGGING_ROUTE if logged else expect["route"]
    crash_file = expect["file"] if "file" in expect else expect["frames"][0]["file"]
    assert (event.error_type, event.route, event.task) == (expect["error_type"], route, expect["task"])
    assert event.environment == "development"
    assert event.frames[0]["file"] == crash_file
    private = [Value(f"#{number}", text) for number, text in enumerate(WEB_CASES[name]["must_not_appear"], start=1)]
    assert find(private, {"event": json.dumps(asdict(event)), "sample-web": stack.log("sample-web")}) == []


@pytest.mark.parametrize("part", ["body", "headers", "cookies"])
def test_the_app_refuses_a_case_that_arrives_incomplete(stack: Stack, part: str) -> None:
    """So a 500 above means the fake PHI really was in the request."""
    assert send(stack, WITH_USER_DETAILS, without=part) == 400


def test_an_error_logged_without_an_exception_sends_nothing(stack: Stack) -> None:
    before, reports = last_event_id(stack), sample_app_reports(stack)

    assert send(stack, LOGGED_WITHOUT_EXCEPTION) == 200

    assert events_after(stack, before, expected=0) == []
    assert sample_app_reports(stack) == reports
    assert "ERROR records.imports -" in stack.log("sample-web")  # it was logged


def test_a_full_stack_tells_the_apps_frames_from_the_libraries(stack: Stack) -> None:
    """Not the fixture's exact lines or library frames, because this stack is real."""
    before = last_event_id(stack)
    assert send(stack, FULL_STACK) == 500

    [event] = events_after(stack, before, expected=1)

    def calls(*, in_app: bool) -> list[tuple[str, str]]:
        return [(frame["file"], frame["function"]) for frame in event.frames if frame["in_app"] is in_app]

    expected = WEB_CASES[FULL_STACK]["expect"]["frames"]
    assert calls(in_app=True) == [(frame["file"], frame["function"]) for frame in expected if frame["in_app"]]
    assert ("json/decoder.py", "decode") in calls(in_app=False)
    assert ("django/core/handlers/base.py", "_get_response") in calls(in_app=False)
    assert all(isinstance(frame["line"], int) for frame in event.frames)


def test_the_apps_own_loggers_print_no_message_text(stack: Stack) -> None:
    before = last_event_id(stack)
    assert send(stack, LOGGED) == 200
    assert len(events_after(stack, before, expected=1)) == 1  # so it can't arrive in a later test

    assert "ERROR records.imports ValueError" in stack.log("sample-web")
    for logger in ("records.imports", "django.request"):
        assert log_through(stack, logger).splitlines() == [f"ERROR {logger} ValueError"]


def test_the_catchers_logger_prints_its_message_and_traceback_in_full(stack: Stack) -> None:
    printed = log_through(stack, "omni_error_catcher")

    assert MESSAGE in printed
    assert "Traceback (most recent call last)" in printed
    assert f"ValueError: {TRACEBACK_TEXT}" in printed


def test_the_catcher_started_without_a_warning(stack: Stack) -> None:
    assert "omni_error_catcher" not in stack.log("sample-web")


def test_the_sample_app_cant_reach_postgres_or_the_trackers_redis(stack: Stack) -> None:
    assert reaches(stack, "receiver", 8000)  # so the probe itself works

    for service, port in (("postgres", 5432), ("redis", 6379)):
        [container] = [container for container in stack.containers() if container.service == service]
        assert container.addresses
        for host in (service, *container.addresses):
            assert not reaches(stack, host, port)
