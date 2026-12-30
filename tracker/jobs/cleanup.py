"""The retention cleanup: deletes expired events, then issues left with none, old hourly counts and old alerts.

Deleting can't be undone. The role can't reach apps, keys or the audit tables, and Postgres refuses to delete an
issue that still has events. Everything else rests on the conditions here.
"""

from collections.abc import Mapping
from datetime import datetime
from time import monotonic, sleep
from typing import Any, NamedTuple

from django.conf import settings

from config.database import role_cursor
from jobs.runner import Incomplete
from jobs.schedule import CLEANUP, MINUTE

STATEMENT_TIMEOUT_MS = 30_000  # for one batch
LOCK_TIMEOUT_MS = 5000
PAUSE_SECONDS = 0.1  # after each batch, so the receiver's writes get their turn
STOP_AFTER_SECONDS = 30 * MINUTE  # below the job's soft limit, or `incomplete` would never be logged


class Step(NamedTuple):
    """One table's expired rows. The names are our own, never input."""

    name: str  # in the run's line
    table: str
    column: str  # the time that decides
    setting: str  # its retention, in days
    batch: int
    also: str = ""  # what else must hold

    @property
    def expired(self) -> str:
        """Days are 24 hours: '1 day' follows the session's time zone, and can be 23 or 25."""
        return (f"{self.column} < COALESCE(%(now)s::timestamptz, now()) - %(days)s * interval '24 hours' "
                f"{self.also}")


# In this order: an issue can go only after its events. Its hourly counts go with it, and its alerts stay without it.
STEPS = (
    Step("events", "events", "received_at", "EVENT_RETENTION_DAYS", 5000),
    Step("issues", "issues", "last_seen", "EVENT_RETENTION_DAYS", 500,
         "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.issue_id = issues.id)"),
    Step("hourly_counts", "issue_hourly_counts", "hour", "HOURLY_COUNT_RETENTION_DAYS", 500),
    Step("alerts", "alert_log", "created_at", "ALERT_LOG_RETENTION_DAYS", 500),
)


def clean_up(now: datetime | None = None) -> Mapping[str, int]:
    """Deletes what has expired, and returns how many rows of each kind. `now` is the database's clock.

    Raises Incomplete, with the counts so far, if it isn't done after 30 minutes. The next run carries on.
    """
    deadline = monotonic() + STOP_AFTER_SECONDS
    counts = {step.name: 0 for step in STEPS}
    for step in STEPS:
        values = {"now": now, "days": getattr(settings, step.setting)}
        # Read once, so rows that expire during the run are left for the next.
        last, highest = 0, _highest(step, values)
        while last < highest:
            if monotonic() >= deadline:
                raise Incomplete(counts)
            ids = _next_batch(step, {**values, "last": last, "highest": highest})
            if not ids:
                break
            counts = {**counts, step.name: counts[step.name] + _delete(step, {**values, "ids": ids})}
            last = ids[-1]
            sleep(PAUSE_SECONDS)
    return counts


def _highest(step: Step, values: Mapping[str, Any]) -> int:
    """The highest expired ID, or 0 if there is none."""
    with role_cursor(CLEANUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(f"SELECT COALESCE(max(id), 0) FROM {step.table} WHERE {step.expired}", values)
        return cursor.fetchone()[0]


def _next_batch(step: Step, values: Mapping[str, Any]) -> list[int]:
    with role_cursor(CLEANUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(f"SELECT id FROM {step.table} WHERE id > %(last)s AND id <= %(highest)s AND {step.expired} "
                       f"ORDER BY id LIMIT {step.batch:d}", values)
        return [row[0] for row in cursor.fetchall()]


def _delete(step: Step, values: Mapping[str, Any]) -> int:
    """Deletes one batch in its own transaction. Returns how many rows went.

    It repeats the cutoff. If a report arrives for an issue as this waits for its lock, Postgres checks that
    condition again on the new row, but not the query that chose the batch.
    """
    with role_cursor(CLEANUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [str(LOCK_TIMEOUT_MS)])
        cursor.execute(f"DELETE FROM {step.table} WHERE id = ANY(%(ids)s) AND {step.expired}", values)
        return cursor.rowcount
