"""The hourly rollup (step 6, D3), as the worker role. Fake data only."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection

from config.database import WrongRole
from errors.models import Event, IssueHourlyCount
from jobs.rollup import _database_now, roll_up
from tests.helpers import an_app, an_event, an_issue, as_role

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 21, 10, 20, tzinfo=UTC)
CURRENT = datetime(2026, 12, 21, 10, tzinfo=UTC)
PREVIOUS = CURRENT - timedelta(hours=1)
OLDER = CURRENT - timedelta(hours=2)
SECOND = timedelta(seconds=1)


def events_at(issue, *times: datetime) -> None:
    for time in times:
        an_event(issue, received_at=time)


def rolled_up(now: datetime | None = NOW) -> dict[str, int]:
    with as_role("worker"):
        return dict(roll_up(now))


def counts(issue) -> dict[datetime, int]:
    return dict(IssueHourlyCount.objects.filter(issue=issue).values_list("hour", "count"))


def row_versions() -> list[tuple]:
    """Where each stored row is. Any write to a row, even of the same value, moves it."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT issue_id, hour, ctid::text FROM issue_hourly_counts ORDER BY 1, 2")
        return cursor.fetchall()


@pytest.fixture
def issue():
    return an_issue(an_app())


def test_counts_each_issue_in_each_hour(issue) -> None:
    other = an_issue(issue.app, fingerprint="v1:" + "cd" * 32)
    events_at(issue, PREVIOUS, CURRENT - SECOND, CURRENT, CURRENT + SECOND, NOW)
    events_at(other, CURRENT)
    assert rolled_up() == {"hours": 2, "rows": 3}
    assert counts(issue) == {PREVIOUS: 2, CURRENT: 3}
    assert counts(other) == {CURRENT: 1}


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/New_York", "Pacific/Chatham"])
def test_hours_are_utc_in_any_session_time_zone(issue, zone: str) -> None:
    """Two of these are not a whole number of hours from UTC. The clock is the database's, in its session's zone."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT now()")
        now = cursor.fetchone()[0].astimezone(UTC)
        cursor.execute(f"SET LOCAL TIME ZONE '{zone}'")
    hour = now.replace(minute=0, second=0, microsecond=0)
    events_at(issue, hour - SECOND, hour, now)
    rolled_up(None)
    with connection.cursor() as cursor:  # Django would misread the stored hours in the other zone
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")
    assert counts(issue) == {hour - timedelta(hours=1): 1, hour: 2}


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/New_York", "Pacific/Chatham"])
def test_the_databases_clock_is_read_right_in_any_session_time_zone(zone: str) -> None:
    """To the second, so a mistake shows whatever the minute the test runs at."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT now()")
        now = cursor.fetchone()[0]
        cursor.execute(f"SET LOCAL TIME ZONE '{zone}'")
    with as_role("worker"):
        assert _database_now() == now.replace(microsecond=0)


def test_a_given_time_in_another_zone_means_the_same_hours(issue) -> None:
    events_at(issue, CURRENT - SECOND, CURRENT)
    rolled_up(NOW.astimezone(ZoneInfo("Asia/Kolkata")))
    assert counts(issue) == {PREVIOUS: 1, CURRENT: 1}


def test_a_second_run_writes_no_rows(issue) -> None:
    events_at(issue, PREVIOUS, CURRENT)
    rolled_up()
    before = row_versions()
    assert len(before) == 2
    assert rolled_up() == {"hours": 2, "rows": 0}
    assert row_versions() == before


def test_only_the_counts_that_changed_are_written(issue) -> None:
    events_at(issue, PREVIOUS, CURRENT)
    rolled_up()
    previous = row_versions()[0]
    events_at(issue, NOW)
    assert rolled_up() == {"hours": 2, "rows": 1}
    assert counts(issue) == {PREVIOUS: 1, CURRENT: 2}
    assert row_versions()[0] == previous


def test_a_late_event_in_the_previous_hour_is_picked_up(issue) -> None:
    events_at(issue, PREVIOUS)
    rolled_up()
    events_at(issue, CURRENT - SECOND)
    rolled_up()
    assert counts(issue) == {PREVIOUS: 2}


def test_older_counts_stay_after_their_events_are_deleted(issue) -> None:
    """One event is left, so a rollup that counted the old hour again would store 1."""
    events_at(issue, OLDER, OLDER + SECOND, CURRENT)
    rolled_up(OLDER + timedelta(minutes=30))
    assert counts(issue) == {OLDER: 2}
    Event.objects.filter(received_at=OLDER).delete()
    rolled_up()
    assert counts(issue) == {OLDER: 2, CURRENT: 1}


def test_no_events_is_no_rows() -> None:
    assert rolled_up() == {"hours": 2, "rows": 0}


def test_it_refuses_another_role(issue) -> None:
    events_at(issue, CURRENT)
    with pytest.raises(WrongRole), as_role("cleanup"):
        roll_up(NOW)
    assert counts(issue) == {}
