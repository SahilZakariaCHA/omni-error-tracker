"""The hourly rollup (step 6, D3), as the worker role. Fake data only."""

import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import DataError, connection

from config.database import WrongRole
from errors.models import Event, IssueHourlyCount
from jobs import rollup
from jobs.rollup import _database_now, roll_up
from tests.helpers import an_app, an_event, an_issue, as_role

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 21, 10, 20, tzinfo=UTC)
CURRENT = datetime(2026, 12, 21, 10, tzinfo=UTC)
PREVIOUS = CURRENT - timedelta(hours=1)
OLDER = CURRENT - timedelta(hours=2)
SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
LIMIT = CURRENT - timedelta(days=8)  # the oldest hour a run may count
WARNING = "job=jobs.rollup status=cut_short"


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
def lines(caplog):
    caplog.set_level(logging.INFO, logger="jobs")
    return lambda: [(record.levelname, record.getMessage().split(" seconds=")[0]) for record in caplog.records
                    if record.name == "jobs"]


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
    """The next run starts one hour before the newest stored, so the hour before that stays. One of its
    events is left, so a rollup that counted it again would store 1."""
    oldest = OLDER - HOUR
    events_at(issue, oldest, oldest + SECOND, OLDER, PREVIOUS)
    rolled_up(PREVIOUS + timedelta(minutes=30))
    assert counts(issue) == {oldest: 2, OLDER: 1, PREVIOUS: 1}
    Event.objects.filter(received_at=oldest).delete()
    events_at(issue, CURRENT)
    assert rolled_up() == {"hours": 3, "rows": 1}
    assert counts(issue) == {oldest: 2, OLDER: 1, PREVIOUS: 1, CURRENT: 1}


def test_no_events_is_no_rows() -> None:
    assert rolled_up() == {"hours": 2, "rows": 0}


def test_it_refuses_another_role(issue) -> None:
    events_at(issue, CURRENT)
    with pytest.raises(WrongRole), as_role("cleanup"):
        roll_up(NOW)
    assert counts(issue) == {}


# Catching up. The test's clock is given; the last run before the gap is a real one.

def test_every_missed_hour_is_filled_and_the_half_counted_one_too(issue, lines) -> None:
    stopped = CURRENT - 5 * HOUR
    events_at(issue, stopped)
    rolled_up(stopped + timedelta(minutes=10))
    assert counts(issue) == {stopped: 1}
    events_at(issue, stopped + timedelta(minutes=40), *(CURRENT - n * HOUR for n in (4, 3, 2, 1, 0)), NOW)
    assert rolled_up() == {"hours": 7, "rows": 6}
    assert counts(issue) == {stopped: 2, **{CURRENT - n * HOUR: 1 for n in (4, 3, 2, 1)}, CURRENT: 2}
    assert lines() == []


def test_a_report_that_commits_after_its_hours_last_count_is_counted_after_an_outage(issue, lines) -> None:
    """Its hour is the one before the newest stored. The worker stops seconds into the next hour, and is
    down for the rest of it, so no run counts that hour again as the previous one."""
    stopped = CURRENT - 3 * HOUR
    steady = an_issue(issue.app, fingerprint="v1:" + "cd" * 32)
    events_at(issue, stopped - HOUR)
    events_at(steady, stopped - HOUR, stopped)
    rolled_up(stopped + SECOND)
    assert counts(issue) == {stopped - HOUR: 1}
    before = row_versions()
    events_at(issue, stopped - SECOND)
    assert rolled_up() == {"hours": 5, "rows": 1}
    assert counts(issue) == {stopped - HOUR: 2}
    # The unchanged rows, one of them in the same hour, were not written again.
    assert [row for row in row_versions() if row[0] == steady.id] == [row for row in before if row[0] == steady.id]
    assert rolled_up() == {"hours": 5, "rows": 0}
    assert lines() == []


def test_with_no_counts_at_all_every_hour_since_the_oldest_event_is_filled(issue, lines) -> None:
    hours = [CURRENT - n * HOUR for n in range(3 * 24 + 1)]
    events_at(issue, *(hour + timedelta(minutes=59) for hour in hours[1:]), CURRENT)
    assert rolled_up() == {"hours": 73, "rows": 73}
    assert counts(issue) == dict.fromkeys(hours, 1)
    assert lines() == []


def test_a_failed_run_keeps_its_hours_and_the_next_carries_on(issue, monkeypatch) -> None:
    hours = [CURRENT - n * HOUR for n in (4, 3, 2, 1, 0)]
    events_at(issue, *hours)
    count, counted = rollup._count, []

    def third_fails(hour: datetime) -> int:
        if len(counted) == 2:
            raise DataError
        counted.append(hour)
        return count(hour)

    monkeypatch.setattr(rollup, "_count", third_fails)
    with as_role("worker"), pytest.raises(DataError):
        roll_up(NOW)
    assert counted == hours[:2]
    assert counts(issue) == dict.fromkeys(hours[:2], 1)
    monkeypatch.setattr(rollup, "_count", count)
    assert rolled_up() == {"hours": 5, "rows": 3}  # from the hour before the newest stored
    assert counts(issue) == dict.fromkeys(hours, 1)


def test_a_gap_past_the_limit_fills_the_last_8_days_and_warns_once(issue, lines) -> None:
    stopped = CURRENT - timedelta(days=9)
    events_at(issue, stopped)
    rolled_up(stopped + timedelta(minutes=10))
    events_at(issue, stopped + HOUR, LIMIT - SECOND, LIMIT, PREVIOUS)
    assert rolled_up() == {"hours": 8 * 24 + 1, "rows": 2}
    assert counts(issue) == {stopped: 1, LIMIT: 1, PREVIOUS: 1}
    assert lines() == [("WARNING", WARNING)]
    assert rolled_up()["rows"] == 0
    assert len(lines()) == 1


def test_the_warning_comes_before_anything_is_counted(issue, lines, monkeypatch) -> None:
    """A run that fails, or is killed, has already said that some hours are lost."""
    def fails(hour: datetime) -> int:
        raise DataError

    events_at(issue, LIMIT - SECOND)
    monkeypatch.setattr(rollup, "_count", fails)
    with as_role("worker"), pytest.raises(DataError):
        roll_up(NOW)
    assert lines() == [("WARNING", WARNING)]


def test_events_left_only_in_the_half_counted_hour_are_cut_short(issue, lines) -> None:
    """The totals match, because the other issue has lost an event to cleanup. Each issue is compared."""
    stopped = CURRENT - timedelta(days=9)
    other = an_issue(issue.app, fingerprint="v1:" + "cd" * 32)
    events_at(issue, stopped)
    events_at(other, stopped, stopped + SECOND)
    rolled_up(stopped + timedelta(minutes=10))
    Event.objects.filter(issue=other, received_at=stopped).delete()
    events_at(issue, stopped + timedelta(minutes=40))
    rolled_up()
    assert counts(issue) == {stopped: 1}
    assert lines() == [("WARNING", WARNING)]


def test_an_issue_first_seen_in_the_half_counted_hour_is_cut_short(issue, lines) -> None:
    stopped = CURRENT - timedelta(days=9)
    events_at(issue, stopped)
    rolled_up(stopped + timedelta(minutes=10))
    events_at(an_issue(issue.app, fingerprint="v1:" + "cd" * 32), stopped + timedelta(minutes=40))
    rolled_up()
    assert lines() == [("WARNING", WARNING)]


def test_an_event_right_after_the_newest_hour_is_cut_short(issue, lines) -> None:
    """The first moment that no run has counted at all."""
    stopped = CURRENT - timedelta(days=9)
    events_at(issue, stopped)
    rolled_up(stopped + timedelta(minutes=10))
    events_at(issue, stopped + HOUR)
    rolled_up()
    assert lines() == [("WARNING", WARNING)]


def test_ten_quiet_days_give_no_warning(issue, lines) -> None:
    stopped = CURRENT - timedelta(days=10)
    events_at(issue, stopped, stopped + SECOND)
    rolled_up(stopped + timedelta(minutes=10))
    assert rolled_up()["rows"] == 0
    assert counts(issue) == {stopped: 2}
    assert lines() == []


@pytest.mark.parametrize(("missed", "expected"), [(LIMIT, []), (LIMIT - SECOND, [("WARNING", WARNING)])])
def test_after_a_gap_only_events_before_the_limit_are_cut_short(issue, lines, missed: datetime, expected) -> None:
    stopped = CURRENT - timedelta(days=9)
    events_at(issue, stopped)
    rolled_up(stopped + timedelta(minutes=10))
    events_at(issue, missed)
    rolled_up()
    assert counts(issue) == {stopped: 1, **({} if expected else {LIMIT: 1})}
    assert lines() == expected


@pytest.mark.parametrize("newest", [LIMIT - HOUR, LIMIT])
def test_an_uncounted_event_before_the_newest_hour_and_the_limit_is_cut_short(issue, lines, newest: datetime) -> None:
    """The start is an hour before the newest stored one, so the limit can cut off that hour alone."""
    events_at(issue, newest - HOUR, newest)
    rolled_up(newest + SECOND)
    rolled_up()
    assert lines() == []  # both hours were counted, so nothing is lost
    events_at(issue, newest - SECOND)
    assert rolled_up()["hours"] == 8 * 24 + 1
    assert counts(issue) == {newest - HOUR: 1, newest: 1}
    assert lines() == [("WARNING", WARNING)]


def test_a_late_event_in_a_newest_hour_at_the_limit_is_counted_without_a_warning(issue, lines) -> None:
    events_at(issue, LIMIT)
    rolled_up(LIMIT + SECOND)
    events_at(issue, LIMIT + SECOND)
    assert rolled_up()["rows"] == 1
    assert counts(issue) == {LIMIT: 2}
    assert lines() == []


def test_an_empty_system_gives_no_warning(lines) -> None:
    rolled_up()
    assert lines() == []


@pytest.mark.parametrize(("oldest", "expected"), [(LIMIT, []), (LIMIT - SECOND, [("WARNING", WARNING)])])
def test_with_no_counts_only_events_before_the_limit_are_cut_short(issue, lines, oldest: datetime, expected) -> None:
    events_at(issue, oldest)
    assert rolled_up()["hours"] == 8 * 24 + 1
    assert counts(issue) == ({} if expected else {LIMIT: 1})
    assert lines() == expected


def test_a_stored_hour_ahead_of_the_clock_does_not_move_the_start(issue) -> None:
    IssueHourlyCount.objects.create(issue=issue, hour=CURRENT + 3 * HOUR, count=1)
    events_at(issue, PREVIOUS)
    assert rolled_up() == {"hours": 2, "rows": 1}
