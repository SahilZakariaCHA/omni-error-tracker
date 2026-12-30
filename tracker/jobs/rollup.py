"""The hourly rollup: events per issue in each UTC hour, for the issue chart and the spike check (D3)."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from config.database import role_cursor
from jobs.schedule import ROLLUP

STATEMENT_TIMEOUT_MS = 30_000  # for one hour of events
HOUR = timedelta(hours=1)

# Writes only a new or changed count: every 5 minutes, most of the previous hour's are the same.
COUNT_ONE_HOUR = """
INSERT INTO issue_hourly_counts (issue_id, hour, count)
SELECT issue_id, %(start)s, count(*) FROM events
WHERE received_at >= %(start)s AND received_at < %(end)s
GROUP BY issue_id
ON CONFLICT (issue_id, hour) DO UPDATE SET count = EXCLUDED.count
WHERE issue_hourly_counts.count <> EXCLUDED.count
"""


def roll_up(now: datetime | None = None) -> Mapping[str, int]:
    """Counts the previous hour again, for late events, then the current one. `now` is the database's clock.

    Each hour is its own transaction, oldest first, so a run that fails keeps the hours it finished.
    """
    current = _utc_hour(now or _database_now())
    hours = (current - HOUR, current)
    return {"hours": len(hours), "rows": sum(_count(hour) for hour in hours)}


def _database_now() -> datetime:
    """Read as seconds. Django labels a returned time with its own time zone, whatever the session's is."""
    with role_cursor(ROLLUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute("SELECT floor(EXTRACT(EPOCH FROM now()))::bigint")
        return datetime.fromtimestamp(cursor.fetchone()[0], UTC)


def _utc_hour(moment: datetime) -> datetime:
    """The start of its hour in UTC. Some time zones are 30 or 45 minutes off, and so are their hours."""
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _count(hour: datetime) -> int:
    """Stores the counts of one hour. Returns how many rows it wrote."""
    with role_cursor(ROLLUP.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(COUNT_ONE_HOUR, {"start": hour, "end": hour + HOUR})
        return cursor.rowcount
