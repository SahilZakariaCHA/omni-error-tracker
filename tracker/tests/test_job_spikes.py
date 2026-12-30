"""Which issues spike (step 6, phase 6a): the thresholds and the baseline, as the worker role. Fake data only.

Nothing is recorded yet. The start point and the cooldown come in phase 6b, and the wait for complete counts in 6c.
Every test that expects no spike also has a matching issue that does spike in the same run.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from itertools import count

import pytest
from django.db import connection
from django.utils import timezone

from alerts.models import AlertLog, AlertRule
from config.database import WrongRole
from errors.models import App, Event, Issue, IssueHourlyCount
from jobs import tasks
from jobs.spikes import find_spikes
from tests.helpers import FRAMES, an_app, an_issue, as_role, logged_in_as

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("default_rules")]
NOW = datetime(2026, 12, 21, 10, 20, tzinfo=UTC)
CURRENT = datetime(2026, 12, 21, 10, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(hours=24)
MOMENT = timedelta(microseconds=1)
_numbers = count()


@pytest.fixture
def app() -> App:
    return an_app()


def an_issue_with(app: App, events: int, *, at: datetime = NOW, **fields) -> Issue:
    """An issue 30 days old, with this many events at one moment."""
    fingerprint = "v1:" + sha256(str(next(_numbers)).encode()).hexdigest()
    issue = an_issue(app, fingerprint=fingerprint, first_seen=at - 30 * DAY, last_seen=at, **fields)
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


def test_finding_a_spike_or_running_the_scheduled_job_records_no_alert(app) -> None:
    """Until 6b and 6c are built, a steady new issue would look like a spike."""
    issue = an_issue_with(app, 50, at=timezone.now() - MINUTE)
    assert spikes(None) == {issue.id: (50, 0)}
    with logged_in_as("worker"), pytest.raises(NotImplementedError):
        tasks.spike_check()
    assert not AlertLog.objects.exists()
