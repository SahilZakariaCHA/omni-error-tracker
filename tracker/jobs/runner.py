"""One run of a job: under its own database role, never beside itself, and with one log line."""

import logging
import time
from collections.abc import Callable, Mapping

from django.db import Error as DatabaseError
from django.db import connection
from psycopg.errors import LockNotAvailable

from config.database import describe, role_cursor
from jobs import logs
from jobs.schedule import Job

# The first of an advisory lock's two numbers; the second is the job's own. Nothing else in this
# database takes advisory locks but Django's migrations, which use the form with one number.
LOCK_SPACE = 6
LOCK_TIMEOUT_MS = 5000


class LockLost(Exception):
    """The run no longer held its lock when it ended, so another may have run beside it."""


class CountsNotReady(Exception):
    """The run needs the rollup's counts, and couldn't make sure that they are complete. It did nothing."""


class Incomplete(Exception):
    """The run stopped at its own time limit, before it was done. What it finished stays, and has been counted."""

    def __init__(self, counts: Mapping[str, int]) -> None:
        super().__init__()
        self.counts = counts


def run(job: Job, work: Callable[[], Mapping[str, int]]) -> None:
    """Does the work, which returns its row counts, and logs how it went.

    An error is logged and raised, but CountsNotReady and Incomplete are only warnings: the next run carries on.
    """
    started = time.monotonic()
    try:
        counts = _work_alone(job, work)
        seconds = time.monotonic() - started
        if counts is None:
            logs.log_run(logging.WARNING, job.task, "skipped", seconds)
        else:
            logs.log_run(logging.INFO, job.task, "ok", seconds, counts)
    except CountsNotReady:
        logs.log_run(logging.WARNING, job.task, "counts_not_ready", time.monotonic() - started)
    except Incomplete as stopped:
        logs.log_run(logging.WARNING, job.task, "incomplete", time.monotonic() - started, stopped.counts)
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
    return _then_unlock(job, work)


def with_lock_of(job: Job, work: Callable[[], object], *, wait_ms: int) -> bool:
    """Does another job's work under that job's lock. False, with nothing done, if the lock isn't free within the wait."""
    try:
        # The statement timeout is longer than the wait, or it could end the wait first, with another error.
        with role_cursor(job.role, timeout_ms=wait_ms + LOCK_TIMEOUT_MS) as cursor:
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", [str(wait_ms)])
            cursor.execute("SELECT pg_advisory_lock(%s, %s)", [LOCK_SPACE, job.lock])
    except DatabaseError as error:
        if isinstance(error.__cause__, LockNotAvailable):
            return False
        raise
    _then_unlock(job, work)
    return True


def _then_unlock[Result](job: Job, work: Callable[[], Result]) -> Result:
    """Does the work under a lock this session holds, and frees it. Fails if the lock was lost on the way."""
    try:
        result = work()
    finally:
        held = _unlock(job)
    if not held:
        raise LockLost
    return result


def _unlock(job: Job) -> bool:
    """True if the lock was still held. On a broken connection, closing it frees the lock."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [LOCK_SPACE, job.lock])
            return cursor.fetchone()[0]
    except DatabaseError:
        connection.close()
        return False
