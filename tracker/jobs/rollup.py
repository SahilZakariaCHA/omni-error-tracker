"""The hourly rollup: events per issue in each UTC hour, for the issue chart and the spike check (D3)."""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from config.database import role_cursor
from jobs import logs
from jobs.schedule import ROLLUP

STATEMENT_TIMEOUT_MS = 30_000  # for one hour of events
HOUR = timedelta(hours=1)
CATCH_UP = timedelta(days=8)  # how far back a run may start

# Writes only a new or changed count: every 5 minutes, most of the previous hour's are the same.
COUNT_ONE_HOUR = """
INSERT INTO issue_hourly_counts (issue_id, hour, count)
SELECT issue_id, %(start)s, count(*) FROM events
WHERE received_at >= %(start)s AND received_at < %(end)s
GROUP BY issue_id
ON CONFLICT (issue_id, hour) DO UPDATE SET count = EXCLUDED.count
WHERE issue_hourly_counts.count <> EXCLUDED.count
"""

# Read as seconds: see _seconds.
NEWEST_COUNT = "SELECT EXTRACT(EPOCH FROM max(hour))::bigint FROM issue_hourly_counts"
OLDEST_EVENT = "SELECT floor(EXTRACT(EPOCH FROM min(received_at)))::bigint FROM events"

# Whether the hours from the start up to the limit hold any event that was never counted. The start's hour
# and the next, the newest stored one, may lack late events, so there each issue's events are compared with
# its count. Nothing after them was ever counted.
UNCOUNTED = """
SELECT EXISTS (SELECT 1 FROM events WHERE received_at >= %(start)s + interval '2 hours' AND received_at < %(limit)s)
    OR EXISTS (SELECT 1
               FROM (SELECT issue_id, date_trunc('hour', received_at, 'UTC') AS hour, count(*) AS stored FROM events
                     WHERE received_at >= %(start)s
                       AND received_at < LEAST(%(start)s + interval '2 hours', %(limit)s)
                     GROUP BY 1, 2) e
               LEFT JOIN issue_hourly_counts c ON c.issue_id = e.issue_id AND c.hour = e.hour
               WHERE e.stored > COALESCE(c.count, 0))
"""


def roll_up(now: datetime | None = None) -> Mapping[str, int]:
    """Counts again from one hour before the newest stored, or the previous hour if earlier, to the current one.

    So late events are picked up, even just before an outage, and so are the hours missed in one. `now` is the database's clock.
    Each hour is its own transaction, oldest first, so a run that fails keeps the hours it finished, and
    the next one carries on from there.
    """
    current = _utc_hour(now or _database_now())
    start = _start(current)
    hours = [start + n * HOUR for n in range((current - start) // HOUR + 1)]
    return {"hours": len(hours), "rows": sum(_count(hour) for hour in hours)}


def _start(current: datetime) -> datetime:
    """The first hour to count. Warns, before anything is counted, if the limit leaves events out for good."""
    limit = current - CATCH_UP
    newest = _seconds(NEWEST_COUNT)
    # With nothing stored, start at the oldest event. With no events either, there is nothing to catch up.
    first = newest - HOUR if newest else _seconds(OLDEST_EVENT) or current
    if first < limit and (newest is None or _uncounted(first, limit)):
        logs.log_run(logging.WARNING, ROLLUP.task, "cut_short", 0)
    return max(limit, min(_utc_hour(first), current - HOUR))


def _uncounted(start: datetime, limit: datetime) -> bool:
    with role_cursor(ROLLUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(UNCOUNTED, {"start": start, "limit": limit})
        return cursor.fetchone()[0]


def _database_now() -> datetime:
    return _seconds("SELECT floor(EXTRACT(EPOCH FROM now()))::bigint")


def _seconds(query: str) -> datetime | None:
    """A time read as seconds. Django labels a returned time with its own time zone, whatever the session's is."""
    with role_cursor(ROLLUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(query)
        seconds = cursor.fetchone()[0]
        return None if seconds is None else datetime.fromtimestamp(seconds, UTC)


def _utc_hour(moment: datetime) -> datetime:
    """The start of its hour in UTC. Some time zones are 30 or 45 minutes off, and so are their hours."""
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _count(hour: datetime) -> int:
    """Stores the counts of one hour. Returns how many rows it wrote."""
    with role_cursor(ROLLUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(COUNT_ONE_HOUR, {"start": hour, "end": hour + HOUR})
        return cursor.rowcount
