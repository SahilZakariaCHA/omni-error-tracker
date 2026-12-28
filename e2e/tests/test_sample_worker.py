"""A sample Celery worker with the catcher installed sends real errors (step 5, phase 3b).

Every task goes through the real broker to a real prefork worker: never Celery's eager mode.
"""

import json
from dataclasses import asdict

import pytest
from sample import (
    CELERY_CASES,
    QUEUE_ROUTE,
    WEB_CASES,
    Event,
    events_after,
    last_event_id,
    requests_logged,
    send,
)
from scan import Value, find
from stack import Stack

IDENTIFIER_IN_NAME = "celery_task_name_holding_an_identifier"
LOGGED = "logged_exception_with_message_and_arguments"
# Parts of Celery's start-up banner. At log level INFO it lists every task by name.
BANNER = ("[config]", "[queues]", "[tasks]", "transport:", "celery@")
# Made up, and only ever printed by the second worker below.
MESSAGE, TRACEBACK_TEXT = "planted-message", "planted-exception"
APP_LOGGERS = ("records.imports", "celery.task", "celery.app.trace")
# A second real worker with a queue and a task of its own, run inside the container. Its output
# comes back to the test, so its planted traceback never enters the container's log.
SECOND_WORKER = f"""
import logging
from sample_site.celery import app

@app.task(bind=True, name="planted.log")
def log(self):
    try:
        raise ValueError("{TRACEBACK_TEXT}")
    except ValueError:
        for name in {(*APP_LOGGERS, "omni_error_catcher")!r}:
            logging.getLogger(name).exception("%s", "{MESSAGE}")
    app.control.shutdown(destination=[self.request.hostname])

log.apply_async(queue="planted")
app.Worker(quiet=True, pool="prefork", concurrency=1, queues=["planted"], hostname="planted@%h").start()
"""


def run_task(stack: Stack, name: str) -> Event:
    """Has sample-web queue the case's task, and returns the one event that arrives."""
    before, requests = last_event_id(stack), requests_logged(stack)
    assert send(stack, name, page=QUEUE_ROUTE) == 200
    [event] = events_after(stack, before, expected=1)
    assert requests_logged(stack) == requests + 1
    return event


def private_values(case: dict) -> list[Value]:
    return [Value(f"#{number}", text) for number, text in enumerate(case["must_not_appear"], start=1)]


def test_every_celery_case_is_covered() -> None:
    assert len(CELERY_CASES) == 2
    assert IDENTIFIER_IN_NAME in CELERY_CASES


@pytest.mark.parametrize("name", CELERY_CASES)
def test_a_failed_task_arrives_once_without_its_fake_phi(stack: Stack, name: str) -> None:
    expect = CELERY_CASES[name]["expect"]

    event = run_task(stack, name)

    # The task raises RuntimeError instead if its arguments didn't all arrive.
    assert (event.error_type, event.route, event.task) == (expect["error_type"], None, expect["task"])
    assert event.environment == "development"
    assert event.frames[0]["file"] == expect["file"]
    places = {"event": json.dumps(asdict(event))}
    places |= {service: stack.log(service) for service in ("sample-worker", "sample-web", "broker")}
    assert find(private_values(CELERY_CASES[name]), places) == []


def test_an_exception_logged_inside_a_task_carries_its_name(stack: Stack) -> None:
    event = run_task(stack, LOGGED)

    assert (event.error_type, event.route, event.task) == ("ValueError", None, "records.tasks.nightly_import")
    assert event.frames[0]["file"] == "records/imports.py"
    log = stack.log("sample-worker")
    assert "ERROR records.imports ValueError" in log  # logged by the app, without its text
    assert find(private_values(WEB_CASES[LOGGED]), {"event": json.dumps(asdict(event)), "sample-worker": log}) == []


def test_the_workers_log_has_no_banner_or_task_name(stack: Stack) -> None:
    run_task(stack, IDENTIFIER_IN_NAME)

    log = stack.log("sample-worker")
    # Celery's own line for the failed task, which holds the task's name and error unless formatted away.
    assert "ERROR celery.app.trace ValueError" in log
    assert [part for part in BANNER if part in log] == []
    assert find(private_values(CELERY_CASES[IDENTIFIER_IN_NAME]), {"sample-worker": log}) == []


def test_the_logging_rules_hold_inside_a_worker(stack: Stack) -> None:
    """Celery normally replaces the logging setup when a worker starts."""
    printed = stack.execute("sample-worker", "python", "-c", SECOND_WORKER)

    for logger in APP_LOGGERS:
        assert printed.splitlines().count(f"ERROR {logger} ValueError") == 1
    # Only the catcher's logger prints the message and the traceback, once each.
    assert f"ERROR omni_error_catcher {MESSAGE}" in printed
    assert "Traceback (most recent call last)" in printed
    assert (printed.count(MESSAGE), printed.count(f"ValueError: {TRACEBACK_TEXT}")) == (1, 1)


def test_the_catcher_started_without_a_warning(stack: Stack) -> None:
    assert "omni_error_catcher" not in stack.log("sample-worker")
