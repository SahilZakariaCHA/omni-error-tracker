"""The retention cleanup: deletes expired events, then issues left with none, old hourly counts and old alerts.

Deleting can't be undone. The role can't reach apps, keys or the audit tables, and Postgres refuses to delete an
issue that still has events. Everything else rests on the conditions here.
"""

from collections.abc import Iterator, Mapping
from datetime import datetime
from time import monotonic, sleep
from typing import Any, NamedTuple

from django.conf import settings
from django.db import Error as DatabaseError
from psycopg.errors import LockNotAvailable, QueryCanceled

from config.database import role_cursor
from jobs.runner import Incomplete
from jobs.schedule import CLEANUP, MINUTE

STATEMENT_TIMEOUT_MS = 30_000  # for one batch
DRY_RUN_TIMEOUT_MS = 300_000  # it counts a whole table at once
LOCK_TIMEOUT_MS = 1000  # below the receiver's 3 seconds: a waiting batch holds the issues it has already locked
PAUSE_SECONDS = 0.1  # after each batch, so the receiver's writes get their turn
STOP_AFTER_SECONDS = 30 * MINUTE  # below the job's soft limit, or `incomplete` would never be logged

# Days are 24 hours: '1 day' follows the session's time zone, and can be 23 or 25.
CUTOFF = "COALESCE(%(now)s::timestamptz, now()) - %(days)s * interval '24 hours'"
HAS_NO_EVENTS = "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.issue_id = issues.id{})"


class Step(NamedTuple):
    """One table's expired rows. The names are our own, never input."""

    name: str  # in the run's line
    table: str
    column: str  # the time that decides
    setting: str  # its retention, in days
    batch: int
    also: str = ""  # what else must hold
    also_in_dry_run: str = ""  # the same, when the steps before it have deleted nothing

    @property
    def expired(self) -> str:
        return f"{self.column} < {CUTOFF} {self.also}"


# In this order: an issue can go only after its events. Its hourly counts go with it, and its alerts stay without it.
STEPS = (
    Step("events", "events", "received_at", "EVENT_RETENTION_DAYS", 5000),
    Step("issues", "issues", "last_seen", "EVENT_RETENTION_DAYS", 500,
         HAS_NO_EVENTS.format(""), HAS_NO_EVENTS.format(f" AND e.received_at >= {CUTOFF}")),
    Step("hourly_counts", "issue_hourly_counts", "hour", "HOURLY_COUNT_RETENTION_DAYS", 500),
    Step("alerts", "alert_log", "created_at", "ALERT_LOG_RETENTION_DAYS", 500),
)


def clean_up(now: datetime | None = None) -> Mapping[str, int]:
    """Deletes what has expired, and returns how many rows of each kind. `now` is the database's clock.

    A batch that times out is rolled back and counted as skipped, and the run moves on to the IDs after it, so
    one locked row can't hold it up. A step that fails doesn't stop the ones after it, and the first error is
    raised at the end. Raises Incomplete, with the counts so far, if it isn't done after 30 minutes. The next run
    carries on.
    """
    deadline = monotonic() + STOP_AFTER_SECONDS
    counts = {**{step.name: 0 for step in STEPS}, "skipped": 0}
    failures: list[DatabaseError] = []
    for step in STEPS:
        try:
            for name, more in _batches(step, now, deadline):
                counts = {**counts, name: counts[name] + more}
        except DatabaseError as error:
            failures = [*failures, error]
        except _OutOfTime:
            if not failures:
                raise Incomplete(counts) from None
            break
    if failures:
        raise failures[0]
    return counts


class _OutOfTime(Exception):
    """Raised between two batches."""


def _batches(step: Step, now: datetime | None, deadline: float) -> Iterator[tuple[str, int]]:
    """Deletes one step's batches. Yields what each adds to the counts."""
    values = {"now": now, "days": getattr(settings, step.setting)}
    # Read once, so rows that expire during the run are left for the next.
    last, highest = 0, _highest(step, values)
    while last < highest:
        if monotonic() >= deadline:
            raise _OutOfTime
        ids = _next_batch(step, {**values, "last": last, "highest": highest})
        if not ids:
            return
        deleted = _delete(step, {**values, "ids": ids})
        yield ("skipped", 1) if deleted is None else (step.name, deleted)
        last = ids[-1]
        sleep(PAUSE_SECONDS)


def would_delete(now: datetime | None = None) -> Mapping[str, int]:
    """How many rows of each kind a run would delete. Deletes nothing: Postgres refuses any write in it.

    The hourly counts include those a run would delete with their issue, because the role can't tell them apart.
    A run doesn't count those, so its number can be lower.
    """
    with role_cursor(CLEANUP.role, timeout_ms=DRY_RUN_TIMEOUT_MS) as cursor:
        cursor.execute("SELECT set_config('transaction_read_only', 'on', true)")
        return {step.name: _count(cursor, step, {"now": now, "days": getattr(settings, step.setting)})
                for step in STEPS}


def _count(cursor: Any, step: Step, values: Mapping[str, Any]) -> int:
    cursor.execute(f"SELECT count(*) FROM {step.table} WHERE {step.column} < {CUTOFF} {step.also_in_dry_run}", values)
    return cursor.fetchone()[0]


def _highest(step: Step, values: Mapping[str, Any]) -> int:
    """The highest expired ID, or 0 if there is none.

    OFFSET 0 makes Postgres find the expired rows first, by the index on their time. Without it, it walks the IDs
    down from the newest, past every row that stays: on a large table that would time out, and nothing would go.
    """
    with role_cursor(CLEANUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute("SELECT COALESCE(max(id), 0) FROM "
                       f"(SELECT id FROM {step.table} WHERE {step.expired} OFFSET 0) expired", values)
        return cursor.fetchone()[0]


def _next_batch(step: Step, values: Mapping[str, Any]) -> list[int]:
    with role_cursor(CLEANUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(f"SELECT id FROM {step.table} WHERE id > %(last)s AND id <= %(highest)s AND {step.expired} "
                       f"ORDER BY id LIMIT {step.batch:d}", values)
        return [row[0] for row in cursor.fetchall()]


def _delete(step: Step, values: Mapping[str, Any]) -> int | None:
    """Deletes one batch in its own transaction. Returns how many rows went, or None if it timed out and none did.

    It repeats the cutoff. If a report arrives for an issue as this waits for its lock, Postgres checks that
    condition again on the new row, but not the query that chose the batch.
    """
    try:
        with role_cursor(CLEANUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", [str(LOCK_TIMEOUT_MS)])
            cursor.execute(f"DELETE FROM {step.table} WHERE id = ANY(%(ids)s) AND {step.expired}", values)
            return cursor.rowcount
    except DatabaseError as error:
        # Several waits, each short enough, can also add up to the statement's timeout.
        if isinstance(error.__cause__, (LockNotAvailable, QueryCanceled)):
            return None
        raise
