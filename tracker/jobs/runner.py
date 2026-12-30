"""One run of a job: under its own database role, never beside itself, and with one log line."""

import logging
import time
from collections.abc import Callable, Mapping

from django.db import Error as DatabaseError
from django.db import connection

from config.database import describe, role_cursor
from jobs import logs
from jobs.schedule import Job

# The first of an advisory lock's two numbers; the second is the job's own. Nothing else in this
# database takes advisory locks but Django's migrations, which use the form with one number.
LOCK_SPACE = 6
LOCK_TIMEOUT_MS = 5000


class LockLost(Exception):
    """The run no longer held its lock when it ended, so another may have run beside it."""


def run(job: Job, work: Callable[[], Mapping[str, int]]) -> None:
    """Does the work, which returns its row counts, and logs how it went. An error is logged and raised."""
    started = time.monotonic()
    try:
        counts = _work_alone(job, work)
        seconds = time.monotonic() - started
        if counts is None:
            logs.log_run(logging.WARNING, job.task, "skipped", seconds)
        else:
            logs.log_run(logging.INFO, job.task, "ok", seconds, counts)
    except Exception as error:
        logs.log_failure(job.task, time.monotonic() - started, describe(error))
        raise


def _work_alone(job: Job, work: Callable[[], Mapping[str, int]]) -> Mapping[str, int] | None:
    """The work's counts, or None if another run holds the job's lock.

    The lock belongs to the session, not to a transaction, because a job makes many. If this process
    dies, or is stopped before it can free the lock, the session ends and the lock with it: Celery
    closes the connection after every task.
    """
    with role_cursor(job.role, timeout_ms=LOCK_TIMEOUT_MS) as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [LOCK_SPACE, job.lock])
        if not cursor.fetchone()[0]:
            return None
    try:
        counts = work()
    finally:
        held = _unlock(job)
    if not held:
        raise LockLost
    return counts


def _unlock(job: Job) -> bool:
    """True if the lock was still held. On a broken connection, closing it frees the lock."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [LOCK_SPACE, job.lock])
            return cursor.fetchone()[0]
    except DatabaseError:
        connection.close()
        return False
