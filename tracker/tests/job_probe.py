"""A worker's app with test-only jobs, for the tests that need a real worker. Loaded by the worker."""

import os
import signal
import time

from django.db import connection

from jobs.celery_app import app
from jobs.runner import run
from jobs.schedule import Job
from tests.jobs_support import PLANTED, PROBE_QUEUE

PROBE = Job(task="probe.database_error", queue=PROBE_QUEUE, role="worker", lock=9001, interval=60, soft_limit=20,
            hard_limit=30)


def _bad_row() -> dict[str, int]:
    """A database error whose own text quotes the value."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT %s::int", [PLANTED])
    return {}


@app.task(name=PROBE.task)
def database_error() -> None:
    run(PROBE, _bad_row)


@app.task(name="probe.unwrapped")
def unwrapped() -> None:
    """An error that only Celery sees and logs."""
    print(PLANTED)
    _bad_row()


@app.task(name="probe.done")
def done() -> None:
    run(Job(task="probe.done", queue=PROBE_QUEUE, role="worker", lock=9002, interval=60, soft_limit=20, hard_limit=30),
        lambda: {"rows": 3})


def _lose_the_session() -> dict[str, int]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(pg_backend_pid())")
    return {}


@app.task(name="probe.lost_session")
def lost_session() -> None:
    run(Job(task="probe.lost_session", queue=PROBE_QUEUE, role="worker", lock=9003, interval=60, soft_limit=20,
            hard_limit=30), _lose_the_session)


# Both share probe.done's lock, so a run of that shows the lock is free again.
@app.task(name="probe.hung", time_limit=1)
def hung() -> None:
    run(Job(task="probe.hung", queue=PROBE_QUEUE, role="worker", lock=9002, interval=60, soft_limit=20, hard_limit=30),
        lambda: time.sleep(60) or {})


@app.task(name="probe.killed")
def killed() -> None:
    run(Job(task="probe.killed", queue=PROBE_QUEUE, role="worker", lock=9002, interval=60, soft_limit=20,
            hard_limit=30), lambda: os.kill(os.getpid(), signal.SIGKILL) or {})


def _sleep_in_the_database() -> dict[str, int]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_sleep(60)")
    return {}


@app.task(name="probe.killed_in_a_statement", time_limit=2)
def killed_in_a_statement() -> None:
    run(Job(task="probe.killed_in_a_statement", queue=PROBE_QUEUE, role="worker", lock=9005, interval=60,
            soft_limit=20, hard_limit=30), _sleep_in_the_database)
