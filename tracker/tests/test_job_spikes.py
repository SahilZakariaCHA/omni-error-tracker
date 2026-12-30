"""The spike check (step 6, phases 6a to 6c), as the worker role: thresholds, baseline, start point, cooldown, and
the wait for complete counts. Fake data only.

Every test that expects no spike also has a matching issue that does spike in the same run.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from inspect import signature
from itertools import count

import pytest
from django.db import connection
from django.utils import timezone

from alerts.models import AlertLog, AlertRule
from config.database import WrongRole
from errors.models import App, Event, Issue, IssueHourlyCount
from jobs import spikes as spike_job
from jobs import tasks
from jobs.runner import LOCK_SPACE, run
from jobs.schedule import ROLLUP, SPIKE_CHECK
from jobs.spikes import RECORD_SPIKES, check_spikes, find_spikes, record_spikes
from tests.helpers import (
    COMMITTING_APPS,
    FRAMES,
    an_app,
    an_issue,
    as_role,
    in_its_own_session,
    logged_in_as,
    session_as,
    wait_until_blocked_by,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("default_rules")]
NOW = datetime(2026, 12, 21, 10, 20, tzinfo=UTC)
CURRENT = datetime(2026, 12, 21, 10, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(hours=24)
MOMENT = timedelta(microseconds=1)
PLANTED = "Fake-Patient-Zebra-1234"
_numbers = count()


@pytest.fixture
def app() -> App:
    return an_app()


def an_issue_with(app: App, events: int, *, at: datetime = NOW, **fields) -> Issue:
    """An issue 30 days old, with this many events at one moment."""
    fingerprint = "v1:" + sha256(str(next(_numbers)).encode()).hexdigest()
    issue = an_issue(app, **{"fingerprint": fingerprint, "first_seen": at - 30 * DAY, "last_seen": at, **fields})
    add_events(issue, events, at)
    return issue


def add_events(issue: Issue, number: int, at: datetime) -> None:
    Event.objects.bulk_create(
        Event(issue=issue, app_id=issue.app_id, environment=issue.environment, frames=FRAMES, timestamp=at,
              received_at=at) for _ in range(number))


def counted(issue: Issue, *daily: int, hour: datetime = CURRENT) -> None:
    """Stored counts for this hour, one for each day before it, yesterday first."""
    IssueHourlyCount.objects.bulk_create(
        IssueHourlyCount(issue=issue, hour=hour - day * DAY, count=number) for day, number in enumerate(daily, 1))


def spikes(now: datetime | None = NOW) -> dict[int, tuple[int, Decimal]]:
    """Each spiking issue, with its events and its baseline."""
    with as_role("worker"):
        found = find_spikes(now)
    assert len({spike.issue_id for spike in found}) == len(found)
    return {spike.issue_id: (spike.events, spike.baseline) for spike in found}


def test_20_events_are_enough_and_19_are_not(app) -> None:
    an_issue_with(app, 19)
    matching = an_issue_with(app, 20)
    assert spikes() == {matching.id: (20, 0)}


def test_exactly_5_times_the_baseline_is_enough_and_one_event_less_is_not(app) -> None:
    under, exactly = an_issue_with(app, 29), an_issue_with(app, 30)
    for issue in (under, exactly):
        counted(issue, *[6] * 7)
    assert spikes() == {exactly.id: (30, 6)}


def test_the_multiple_is_exact_decimal_arithmetic(app) -> None:
    """In floating point 1.1 times 70 is just over 77."""
    AlertRule.objects.filter(kind="spike").update(spike_multiplier=Decimal("1.10"))
    issue = an_issue_with(app, 77)
    counted(issue, *[70] * 7)
    assert spikes() == {issue.id: (77, 70)}


def test_one_busy_day_of_7_does_not_move_the_median(app) -> None:
    """The average would be 34, and 5 times that is far above 30."""
    issue = an_issue_with(app, 30)
    counted(issue, 6, 6, 200, 6, 6, 6, 6)
    assert spikes() == {issue.id: (30, 6)}


def test_one_quiet_day_of_7_does_not_move_the_median(app) -> None:
    steady, matching = an_issue_with(app, 29), an_issue_with(app, 30)
    for issue in (steady, matching):
        counted(issue, 6, 6, 0, 6, 6, 6, 6)
    assert spikes() == {matching.id: (30, 6)}


def test_hours_with_no_stored_count_are_quiet_ones(app) -> None:
    """3 days of 7 have a count, so the median day has none. With a 4th, the median is that count."""
    three, four = an_issue_with(app, 30), an_issue_with(app, 30)
    counted(three, *[100] * 3)
    counted(four, *[100] * 4)
    assert spikes() == {three.id: (30, 0)}


def test_only_the_same_hours_of_the_last_7_days_are_compared(app) -> None:
    """Not the 8th day, not today's own counts, and not the hours on either side."""
    issue = an_issue_with(app, 30)
    IssueHourlyCount.objects.bulk_create(
        IssueHourlyCount(issue=issue, hour=hour, count=500)
        for hour in [CURRENT, CURRENT - HOUR, CURRENT - 8 * DAY, CURRENT - 8 * DAY - HOUR,
                     *(CURRENT - day * DAY + side * HOUR for day in range(1, 8) for side in (1, -2))])
    assert spikes() == {issue.id: (30, 0)}


@pytest.mark.parametrize("now", [datetime(2026, 12, 21, 9, 5, tzinfo=UTC), datetime(2026, 12, 21, 0, 5, tzinfo=UTC)])
def test_a_busy_hour_that_begins_is_not_a_spike(app, now: datetime) -> None:
    """At 5 past, most of the 60 minutes are in the quiet hour before. Just after midnight, that is another day's."""
    hour = now.replace(minute=0)
    usual, matching = an_issue_with(app, 50, at=now), an_issue_with(app, 50, at=now)
    counted(usual, *[100] * 7, hour=hour)
    counted(usual, *[1] * 7, hour=hour - HOUR)
    assert spikes(now) == {matching.id: (50, 0)}


def test_a_busy_hour_that_ends_is_not_a_spike(app) -> None:
    usual, matching = an_issue_with(app, 50), an_issue_with(app, 50)
    counted(usual, *[1] * 7)
    counted(usual, *[100] * 7, hour=CURRENT - HOUR)
    assert spikes() == {matching.id: (50, 0)}


def test_only_the_last_60_minutes_count(app) -> None:
    early, late = an_issue_with(app, 19), an_issue_with(app, 19)
    add_events(early, 1, NOW - HOUR)
    add_events(late, 1, NOW + MOMENT)
    matching = an_issue_with(app, 19)
    add_events(matching, 1, NOW - HOUR + MOMENT)
    assert spikes() == {matching.id: (20, 0)}


def test_an_apps_own_thresholds_are_used(app) -> None:
    """One app is stricter than the general rule on both, and one is looser on both."""
    other, strict, loose = app, an_app("strict-app"), an_app("loose-app")
    for owner, multiplier, least in ((strict, 10, 40), (loose, 2, 5)):
        AlertRule.objects.create(kind="spike", app=owner, spike_multiplier=multiplier, spike_min_count=least,
                                 updated_by="subject-1")
    expected = {}
    for owner, events, baseline, found in (
            (other, 19, 0, False), (other, 20, 0, True), (other, 49, 10, False), (other, 50, 10, True),
            (strict, 39, 0, False), (strict, 40, 0, True), (strict, 99, 10, False), (strict, 100, 10, True),
            (loose, 4, 0, False), (loose, 5, 0, True), (loose, 19, 10, False), (loose, 20, 10, True)):
        issue = an_issue_with(owner, events)
        counted(issue, *[baseline] * 7)
        if found:
            expected[issue.id] = (events, baseline)
    assert spikes() == expected


def test_each_spike_names_the_rule_that_found_it(app) -> None:
    own = AlertRule.objects.create(kind="spike", app=app, spike_multiplier=2, spike_min_count=5, updated_by="subject-1")
    mine, other = an_issue_with(app, 5), an_issue_with(an_app("other-app"), 20)
    with as_role("worker"):
        rules = {spike.issue_id: spike.rule_id for spike in find_spikes(NOW)}
    assert rules == {mine.id: own.id, other.id: AlertRule.objects.get(kind="spike", app=None).id}


@pytest.mark.parametrize("fields", [
    {"environment": "staging"}, {"status": "ignored"},
    {"status": "resolved", "resolved_at": NOW, "resolved_by": "subject-1"}],
    ids=lambda fields: next(iter(fields.values())))
def test_other_environments_and_closed_issues_do_not_spike(app, fields: dict) -> None:
    an_issue_with(app, 50, **fields)
    matching = an_issue_with(app, 50)
    assert spikes() == {matching.id: (50, 0)}


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/New_York", "Pacific/Chatham"])
def test_hours_are_utc_in_any_session_time_zone(app, zone: str) -> None:
    """New York's clocks change on 8 March 2026, inside these 7 days, so one of its days has 23 hours."""
    now = datetime(2026, 3, 11, 10, 20, tzinfo=UTC)
    hour = now.replace(minute=0)
    usual, matching = an_issue_with(app, 29, at=now), an_issue_with(app, 30, at=now)
    for issue in (usual, matching):
        counted(issue, *[6] * 7, hour=hour)
    with connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL TIME ZONE '{zone}'")
    assert spikes(now) == {matching.id: (30, 6)}


def test_without_a_given_time_the_databases_clock_is_used(app) -> None:
    now = timezone.now()
    an_issue_with(app, 20, at=now - HOUR - MINUTE)
    matching = an_issue_with(app, 20, at=now - HOUR + 2 * MINUTE)
    assert spikes(None) == {matching.id: (20, 0)}


def test_it_refuses_another_role(app) -> None:
    matching = an_issue_with(app, 20)
    with pytest.raises(WrongRole), as_role("cleanup"):
        find_spikes(NOW)
    assert spikes() == {matching.id: (20, 0)}


# The start point: the later of first_seen and regressed_at.

STEADY = 30  # events an hour


def steady_since(start: datetime, app: App, events: int, **fields) -> Issue:
    """30 events in every hour from its start, and this many in the last 60 minutes."""
    issue = an_issue_with(app, events, **{"first_seen": start, **fields})
    first, last = start.replace(minute=0), CURRENT
    IssueHourlyCount.objects.bulk_create(
        IssueHourlyCount(issue=issue, hour=first + n * HOUR, count=STEADY) for n in range((last - first) // HOUR + 1))
    return issue


def test_a_steady_issue_2_days_old_does_not_spike(app) -> None:
    """Five of the last 7 days are from before it existed. Counted as 0, they would make its baseline 0."""
    steady_since(NOW - 2 * DAY, app, STEADY)
    steady_since(NOW - 2 * DAY, app, 5 * STEADY - 1)
    rising = steady_since(NOW - 2 * DAY, app, 5 * STEADY)
    assert spikes() == {rising.id: (150, 30)}


def test_a_steady_issue_2_days_after_it_came_back_does_not_spike(app) -> None:
    """It was quiet for weeks while it was resolved."""
    back = {"first_seen": NOW - 30 * DAY, "regressed_at": NOW - 2 * DAY}
    steady_since(NOW - 2 * DAY, app, STEADY, **back)
    rising = steady_since(NOW - 2 * DAY, app, 5 * STEADY, **back)
    assert spikes() == {rising.id: (150, 30)}


def test_a_quiet_day_after_the_start_counts_as_0_and_a_day_before_it_is_left_out(app) -> None:
    """3 days to compare: 60, none stored, none stored. The median is 0. With 2 days, it is 30."""
    three = an_issue_with(app, 20, first_seen=CURRENT - 3 * DAY - HOUR)
    two = an_issue_with(app, 150, first_seen=CURRENT - 2 * DAY - HOUR)
    under = an_issue_with(app, 149, first_seen=CURRENT - 2 * DAY - HOUR)
    for issue in (three, two, under):
        counted(issue, 60)
        counted(issue, 60, hour=CURRENT - HOUR)
    assert spikes() == {three.id: (20, 0), two.id: (150, 30)}


def test_counts_from_before_it_came_back_are_left_out(app) -> None:
    """It was far busier before it was resolved, which must not hide a spike now."""
    issue = an_issue_with(app, 150, regressed_at=CURRENT - 2 * DAY - HOUR)
    for hour in (CURRENT, CURRENT - HOUR):
        counted(issue, 30, 30, 900, 900, 900, 900, 900, hour=hour)
    assert spikes() == {issue.id: (150, 30)}


@pytest.mark.parametrize("back", [False, True], ids=["new", "came back"])
@pytest.mark.parametrize("now", [CURRENT, NOW, CURRENT + HOUR - MOMENT], ids=["10:00", "10:20", "just before 11:00"])
def test_nothing_spikes_until_both_hours_have_a_full_past_day(app, now: datetime, back: bool) -> None:
    """The last 60 minutes touch the hours from 09:00 and 10:00, so the issue must have begun by 09:00 yesterday."""
    def started(at: datetime) -> dict[str, datetime]:
        return {"first_seen": at - 30 * DAY, "regressed_at": at} if back else {"first_seen": at}

    an_issue_with(app, 50, at=now, **started(CURRENT - HOUR - DAY + MOMENT))
    matching = an_issue_with(app, 50, at=now, **started(CURRENT - HOUR - DAY))
    assert spikes(now) == {matching.id: (50, 0)}


def test_a_busy_hour_with_no_past_day_yet_is_not_a_spike(app) -> None:
    """It began at 09:01 yesterday, and is busy from 09:00 and quiet from 10:00 every day. At 10:05 today, yesterday's
    quiet hour is a full one and its busy hour isn't. Compared with the quiet one alone, a usual morning would spike."""
    at_5_past = CURRENT + 5 * MINUTE
    issue = an_issue_with(app, 100, at=CURRENT - 5 * MINUTE, first_seen=CURRENT - HOUR - DAY + MINUTE)
    counted(issue, 2)
    counted(issue, 100, hour=CURRENT - HOUR)
    matching = an_issue_with(app, 50, at=at_5_past)
    assert spikes(at_5_past) == {matching.id: (50, 0)}


def test_a_real_spike_alerts_as_soon_as_both_hours_can_be_compared(app) -> None:
    """Begun at 09:01 yesterday, so at 10:59 it is skipped and at 11:00 it isn't."""
    began = CURRENT - HOUR - DAY + MINUTE
    under, issue = (an_issue_with(app, 0, first_seen=began) for _ in range(2))
    for each, events in ((under, 149), (issue, 150)):
        counted(each, 30)
        counted(each, 30, hour=CURRENT + HOUR)
        add_events(each, events, CURRENT + 30 * MINUTE)
    matching = an_issue_with(app, 50, at=CURRENT + 30 * MINUTE)
    assert spikes(CURRENT + HOUR - MINUTE) == {matching.id: (50, 0)}
    assert spikes(CURRENT + HOUR) == {matching.id: (50, 0), issue.id: (150, 30)}


# Recording, and the cooldown of 6 hours.

def recorded(now: datetime) -> dict[str, int]:
    """One run. The database sets created_at itself, so the owner then moves it to the test's clock."""
    before = list(AlertLog.objects.values_list("id", flat=True))
    with as_role("worker"):
        result = dict(record_spikes(now))
    AlertLog.objects.exclude(id__in=before).update(created_at=now)
    return result


def spike_alerts() -> list[tuple]:
    return list(AlertLog.objects.filter(kind="spike").order_by("id").values_list("issue", "window_start", "status"))


def test_a_spike_gives_one_pending_alert_and_running_again_gives_none(app) -> None:
    issue = an_issue_with(app, 50)
    an_issue_with(app, 19)
    assert recorded(NOW) == {"spikes": 1}
    alert = AlertLog.objects.get()
    assert (alert.issue, alert.rule, alert.kind) == (issue, AlertRule.objects.get(kind="spike"), "spike")
    assert (alert.window_start, alert.status, alert.attempts, alert.sent_at) == (CURRENT, "pending", 0, None)
    later = an_issue_with(app, 50)
    assert recorded(NOW + MINUTE) == {"spikes": 1}
    assert spike_alerts() == [(issue.id, CURRENT, "pending"), (later.id, CURRENT, "pending")]


def test_the_cooldown_runs_from_the_alert_and_not_from_its_window(app) -> None:
    """Alerted at 09:50 for the hour from 09:00."""
    made = CURRENT - 10 * MINUTE
    issue = an_issue_with(app, 50, at=made)
    assert recorded(made) == {"spikes": 1}
    for minutes, found in ((320, 0), (361, 1)):  # 15:10 and 15:51
        add_events(issue, 50, made + minutes * MINUTE)
        matching = an_issue_with(app, 50, at=made + minutes * MINUTE)
        assert recorded(made + minutes * MINUTE) == {"spikes": found + 1}
        assert matching.id in [alert[0] for alert in spike_alerts()]
    assert [alert[1] for alert in spike_alerts() if alert[0] == issue.id] == [CURRENT - HOUR, CURRENT + 5 * HOUR]


def test_a_spike_of_7_hours_alerts_twice(app) -> None:
    """From 09:50, checked every 10 minutes."""
    begins = CURRENT - 10 * MINUTE
    issue = an_issue_with(app, 0, at=begins)
    made = []
    for n in range(7 * 6):
        now = begins + n * 10 * MINUTE
        add_events(issue, 25, now)
        made += [now] * recorded(now)["spikes"]
    assert made == [begins, begins + 6 * HOUR]


@pytest.mark.parametrize(("earlier", "found"), [
    ({"status": "sent"}, 0), ({"status": "failed"}, 0), ({"status": "suppressed"}, 1), ({"kind": "regression"}, 1)],
    ids=["sent", "failed", "suppressed", "another kind"])
def test_which_earlier_alerts_start_the_cooldown(app, earlier: dict, found: int) -> None:
    issue = an_issue_with(app, 50)
    AlertLog.objects.create(**{"issue": issue, "kind": "spike", "window_start": CURRENT - HOUR, **earlier})
    AlertLog.objects.update(created_at=NOW - HOUR)
    an_issue_with(app, 50)
    assert recorded(NOW) == {"spikes": found + 1}


def test_an_apps_own_cooldown_is_used(app) -> None:
    AlertRule.objects.create(kind="spike", app=app, spike_multiplier=5, spike_min_count=20, cooldown_hours=2,
                             updated_by="subject-1")
    mine, other = an_issue_with(app, 50), an_issue_with(an_app("other-app"), 50)
    assert recorded(NOW) == {"spikes": 2}
    for issue in (mine, other):
        add_events(issue, 50, NOW + 2 * HOUR)
    assert recorded(NOW + 2 * HOUR) == {"spikes": 1}
    assert spike_alerts()[-1] == (mine.id, CURRENT + 2 * HOUR, "pending")


def test_the_longest_cooldown_the_column_holds_does_not_fail_the_run(app) -> None:
    AlertRule.objects.filter(kind="spike").update(cooldown_hours=2**31 - 1)
    issue = an_issue_with(app, 50)
    assert recorded(NOW) == {"spikes": 1}
    add_events(issue, 50, NOW + HOUR)
    assert recorded(NOW + HOUR) == {"spikes": 0}


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_two_checks_at_once_record_a_spike_once() -> None:
    """With the job's lock bypassed. The first check's insert is held uncommitted until the second waits for it."""
    issue = an_issue_with(an_app(), 50)
    with ThreadPoolExecutor(1) as pool, session_as("worker") as first:
        assert first.execute(RECORD_SPIKES, {"now": NOW}).rowcount == 1

        def second_check() -> dict[str, int]:
            with logged_in_as("worker"):
                return dict(record_spikes(NOW))

        second = in_its_own_session(pool, second_check)
        wait_until_blocked_by(first.info.backend_pid)
        first.commit()
        assert second.result(timeout=10) == {"spikes": 0}
    assert spike_alerts() == [(issue.id, CURRENT, "pending")]


# Complete counts. The check waits for the rollup's lock and runs the rollup itself first (D8).

def steady_events(app: App, last_hour: int = STEADY, now: datetime = NOW) -> Issue:
    """3 days old: 30 events in each hour and this many in the last 60 minutes, and no hourly count stored."""
    issue = an_issue_with(app, last_hour, at=now, first_seen=now - 3 * DAY)
    for n in range(1, 73):
        add_events(issue, STEADY, now - n * HOUR)
    return issue


def scheduled_run(now: datetime | None = NOW, *, wait_ms: int = 10_000) -> None:
    with logged_in_as("worker"):
        run(SPIKE_CHECK, lambda: check_spikes(now, wait_ms=wait_ms))


@pytest.fixture
def lines(caplog):
    caplog.set_level(logging.DEBUG)
    return lambda: [record.getMessage().split(" seconds=")[0] for record in caplog.records if record.name == "jobs"]


@pytest.fixture
def rollup_running():
    """Another session that holds the rollup's lock."""
    with session_as("worker") as session:
        session.autocommit = True
        session.execute("SELECT pg_advisory_lock(%s, %s)", [LOCK_SPACE, ROLLUP.lock])
        yield session


def release(session) -> None:
    session.execute("SELECT pg_advisory_unlock(%s, %s)", [LOCK_SPACE, ROLLUP.lock])


def is_free(job) -> bool:
    with session_as("worker") as other:
        return other.execute("SELECT pg_try_advisory_lock(%s, %s)", [LOCK_SPACE, job.lock]).fetchone()[0]


def test_with_no_counts_every_hour_is_filled_first(app, lines) -> None:
    """Without that, every past hour would look quiet, and the steady issue would alert."""
    steady, rising = steady_events(app), steady_events(app, 5 * STEADY)
    assert set(spikes()) == {steady.id, rising.id}
    scheduled_run()
    assert spike_alerts() == [(rising.id, CURRENT, "pending")]
    assert IssueHourlyCount.objects.filter(issue=steady, count=STEADY).count() == 73
    assert lines() == ["job=jobs.spike_check status=ok"]


def test_while_the_rollup_keeps_its_lock_nothing_is_checked(app, lines, rollup_running) -> None:
    steady_events(app)
    rising = steady_events(app, 5 * STEADY)
    scheduled_run(wait_ms=200)
    assert lines() == ["job=jobs.spike_check status=counts_not_ready"]
    assert not AlertLog.objects.exists()
    assert not IssueHourlyCount.objects.exists()
    release(rollup_running)
    scheduled_run()
    assert spike_alerts() == [(rising.id, CURRENT, "pending")]


def test_when_the_rollup_frees_its_lock_during_the_wait_the_check_runs(app, lines, rollup_running) -> None:
    steady_events(app)
    rising = steady_events(app, 5 * STEADY)

    def free_it_once_waited_for() -> None:
        wait_until_blocked_by(rollup_running.info.backend_pid)
        release(rollup_running)

    with ThreadPoolExecutor(1) as pool:
        freed = pool.submit(free_it_once_waited_for)
        scheduled_run()
        freed.result(timeout=10)
    assert spike_alerts() == [(rising.id, CURRENT, "pending")]
    assert lines() == ["job=jobs.spike_check status=ok"]


def test_the_wait_is_60_seconds_unless_told_otherwise() -> None:
    assert signature(check_spikes).parameters["wait_ms"].default == 60_000


def test_when_the_rollup_fails_there_is_no_alert(app, lines, caplog, monkeypatch) -> None:
    rising = steady_events(app, 5 * STEADY)

    def broken(now: datetime | None) -> None:
        raise ValueError(PLANTED)

    with monkeypatch.context() as patch, pytest.raises(ValueError, match=PLANTED):
        patch.setattr(spike_job, "roll_up", broken)
        scheduled_run()
    assert lines() == ["job=jobs.spike_check status=failed"]
    assert PLANTED not in caplog.text
    assert not AlertLog.objects.exists()
    assert is_free(ROLLUP)
    assert is_free(SPIKE_CHECK)
    scheduled_run()
    assert spike_alerts() == [(rising.id, CURRENT, "pending")]


def test_the_rollups_lock_is_held_for_the_rollup_only(app, monkeypatch) -> None:
    free = []
    monkeypatch.setattr(spike_job, "roll_up", lambda now: free.append(is_free(ROLLUP)))
    monkeypatch.setattr(spike_job, "record_spikes", lambda now: free.append(is_free(ROLLUP)) or {})
    scheduled_run()
    assert free == [False, True]


def test_the_scheduled_task_records_spikes_and_logs_only_numbers(lines, caplog) -> None:
    planted = App.objects.create(name="planted-app", display_name=PLANTED)
    now = timezone.now() - MINUTE  # the database's now() is when this test's transaction began
    steady_events(planted, now=now)
    rising = an_issue_with(planted, 50, at=now, error_type=PLANTED)
    with logged_in_as("worker"):
        tasks.spike_check()
    assert [(issue, status) for issue, _, status in spike_alerts()] == [(rising.id, "pending")]
    assert lines() == ["job=jobs.spike_check status=ok"]
    assert caplog.messages[-1].endswith(" spikes=1")
    assert PLANTED not in caplog.text
    assert "planted-app" not in caplog.text
