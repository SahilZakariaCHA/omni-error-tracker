"""The retention cleanup (step 6, phases 7a and 7b), as the cleanup role. Fake data only."""

import logging
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from inspect import signature
from itertools import count

import pytest
from django.db import connection
from django.utils import timezone

from alerts.models import AlertLog
from config.database import WrongRole
from errors.models import App, Event, Issue, IssueHourlyCount
from jobs import cleanup, tasks
from jobs.cleanup import STEPS, clean_up
from jobs.runner import Incomplete, run
from jobs.schedule import CLEANUP
from tests.helpers import (
    an_app,
    an_audit_row,
    an_event,
    an_export,
    an_issue,
    as_role,
    logged_in_as,
)
from tests.receiver_support import a_key

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 21, 3, 15, tzinfo=UTC)
MOMENT = timedelta(microseconds=1)
HOUR = timedelta(hours=1)
DAY = timedelta(hours=24)
EVENTS_KEPT, COUNTS_KEPT, ALERTS_KEPT = 90 * DAY, 395 * DAY, 395 * DAY
EXPIRED = NOW - EVENTS_KEPT - MOMENT
NOTHING = {"events": 0, "issues": 0, "hourly_counts": 0, "alerts": 0}
UNTOUCHABLE = ("audit_log", "audit_exports", "apps", "app_keys")
_numbers = count()


@pytest.fixture(autouse=True)
def no_pause(monkeypatch) -> None:
    monkeypatch.setattr(cleanup, "PAUSE_SECONDS", 0)


@pytest.fixture
def small_batches(monkeypatch) -> None:
    """Two rows in each batch of every step."""
    monkeypatch.setattr(cleanup, "STEPS", tuple(step._replace(batch=2) for step in STEPS))


@pytest.fixture
def lines(caplog):
    caplog.set_level(logging.DEBUG)
    return lambda: [(record.levelname, record.getMessage()) for record in caplog.records if record.name == "jobs"]


@pytest.fixture
def app() -> App:
    return an_app()


def issue_last_seen(app: App, at: datetime, *event_times: datetime) -> Issue:
    fingerprint = "v1:" + sha256(str(next(_numbers)).encode()).hexdigest()
    issue = an_issue(app, fingerprint=fingerprint, first_seen=at, last_seen=at)
    for time in event_times:
        an_event(issue, received_at=time)
    return issue


def an_alert(issue: Issue, created_at: datetime) -> AlertLog:
    alert = AlertLog.objects.create(issue=issue, kind="new_issue", window_start=created_at, status="sent")
    AlertLog.objects.filter(id=alert.id).update(created_at=created_at)
    return alert


def cleaned(now: datetime | None = NOW) -> dict[str, int]:
    with as_role("cleanup"):
        return dict(clean_up(now))


def left(model) -> set[int]:
    return set(model.objects.values_list("id", flat=True))


def contents(table: str) -> list[tuple]:
    """Every column of every row. The migration role can't read the audit tables, nor the readonly role the key hashes."""
    query = f"SELECT * FROM {table} ORDER BY id"
    if table.startswith("audit"):
        with as_role("readonly") as cursor:
            cursor.execute(query)
            return cursor.fetchall()
    with connection.cursor() as cursor:
        cursor.execute(query)
        return cursor.fetchall()


def test_events_past_the_cutoff_go_and_those_at_it_stay(app) -> None:
    issue = issue_last_seen(app, NOW)
    an_event(issue, received_at=EXPIRED)
    kept = {an_event(issue, received_at=at).id for at in (NOW - EVENTS_KEPT, NOW)}
    assert cleaned() == {**NOTHING, "events": 1}
    assert left(Event) == kept


def test_issues_past_the_cutoff_go_and_those_at_it_stay(app) -> None:
    """Issues follow the events' retention."""
    issue_last_seen(app, EXPIRED)
    kept = {issue_last_seen(app, at).id for at in (NOW - EVENTS_KEPT, NOW)}
    assert cleaned() == {**NOTHING, "issues": 1}
    assert left(Issue) == kept


def test_hourly_counts_past_the_cutoff_go_and_those_at_it_stay(app) -> None:
    now = NOW.replace(minute=0)  # counts are on the hour, so one can lie exactly at the cutoff
    issue = issue_last_seen(app, now)
    _, at_it, new = (IssueHourlyCount.objects.create(issue=issue, hour=hour, count=1)
                     for hour in (now - COUNTS_KEPT - HOUR, now - COUNTS_KEPT, now))
    assert cleaned(now) == {**NOTHING, "hourly_counts": 1}
    assert left(IssueHourlyCount) == {at_it.id, new.id}


def test_alerts_past_the_cutoff_go_and_those_at_it_stay(app) -> None:
    issue = issue_last_seen(app, NOW)
    an_alert(issue, NOW - ALERTS_KEPT - MOMENT)
    kept = {an_alert(issue, at).id for at in (NOW - ALERTS_KEPT, NOW)}
    assert cleaned() == {**NOTHING, "alerts": 1}
    assert left(AlertLog) == kept


def test_each_table_follows_its_own_setting(app, settings) -> None:
    settings.EVENT_RETENTION_DAYS, settings.HOURLY_COUNT_RETENTION_DAYS, settings.ALERT_LOG_RETENTION_DAYS = 30, 40, 50
    now = NOW.replace(minute=0)
    issue = issue_last_seen(app, now)
    for days in (29, 31, 39, 41, 49, 51):
        at = now - days * DAY
        an_event(issue, received_at=at)
        IssueHourlyCount.objects.create(issue=issue, hour=at, count=1)
        an_alert(issue, at)
    assert cleaned(now) == {"events": 5, "issues": 0, "hourly_counts": 3, "alerts": 1}


def test_an_issue_with_one_remaining_event_stays(app) -> None:
    """Its last_seen alone would let it go. An event that is left always keeps its issue."""
    holding = issue_last_seen(app, EXPIRED, EXPIRED, NOW - EVENTS_KEPT)
    issue_last_seen(app, EXPIRED, EXPIRED, EXPIRED)
    assert cleaned() == {**NOTHING, "events": 3, "issues": 1}
    assert left(Issue) == {holding.id}
    assert Event.objects.get().issue_id == holding.id


def test_an_issues_counts_go_with_it_and_its_alerts_stay_without_it(app) -> None:
    gone, kept = issue_last_seen(app, EXPIRED), issue_last_seen(app, NOW)
    recent = NOW.replace(minute=0) - 91 * DAY
    for issue in (gone, kept):
        IssueHourlyCount.objects.create(issue=issue, hour=recent, count=1)
        an_alert(issue, recent)
    assert cleaned() == {**NOTHING, "issues": 1}
    assert list(IssueHourlyCount.objects.values_list("issue", flat=True)) == [kept.id]
    assert list(AlertLog.objects.order_by("id").values_list("issue", "status")) == [(None, "sent"), (kept.id, "sent")]


def test_apps_keys_and_the_audit_tables_are_untouched(app) -> None:
    """All of them hold rows, the app's three counters aren't 0, and the run deletes from every table it may."""
    App.objects.filter(id=app.id).update(scrubbed_count=1, invalid_report_count=2, app_mismatch_count=3)
    App.objects.update(created_at=NOW - 3650 * DAY)
    a_key("sample-app", "production")
    an_audit_row()
    an_export()
    old = NOW.replace(minute=0) - 400 * DAY
    live = issue_last_seen(app, NOW, EXPIRED)
    issue_last_seen(app, EXPIRED)
    IssueHourlyCount.objects.create(issue=live, hour=old, count=1)
    an_alert(live, old)
    before = {table: contents(table) for table in UNTOUCHABLE}
    assert all(before.values())
    assert cleaned() == dict.fromkeys(NOTHING, 1)
    assert {table: contents(table) for table in UNTOUCHABLE} == before


def test_every_batch_is_deleted(app, small_batches) -> None:
    now = NOW.replace(minute=0)
    live = issue_last_seen(app, now, *[EXPIRED - HOUR] * 5, now)
    for n in range(5):
        issue_last_seen(app, EXPIRED - HOUR)
        IssueHourlyCount.objects.create(issue=live, hour=now - COUNTS_KEPT - (n + 1) * HOUR, count=1)
        an_alert(live, now - ALERTS_KEPT - (n + 1) * HOUR)
    assert cleaned(now) == dict.fromkeys(NOTHING, 5)
    assert (left(Issue), Event.objects.count()) == ({live.id}, 1)
    assert cleaned(now) == NOTHING


def test_a_row_that_must_stay_between_two_batches_stays(app, small_batches) -> None:
    issue = issue_last_seen(app, NOW)
    made = [(at, an_event(issue, received_at=at).id) for at in [EXPIRED, NOW, EXPIRED] * 4]
    kept = {event for at, event in made if at == NOW}
    assert cleaned()["events"] == 8
    assert left(Event) == kept


def test_it_stops_at_its_time_limit_and_the_next_run_carries_on(app, small_batches, lines, monkeypatch) -> None:
    """Each look at the clock takes 10 of its 30 minutes: it starts, deletes two batches, and stops."""
    issue = issue_last_seen(app, NOW, *[EXPIRED] * 7)
    clock = count(step=600)
    with monkeypatch.context() as patch, logged_in_as("cleanup"):
        patch.setattr(cleanup, "monotonic", lambda: next(clock))
        run(CLEANUP, lambda: clean_up(NOW))
    assert Event.objects.filter(issue=issue).count() == 3
    [(level, line)] = lines()
    assert (level, line.split(" seconds=")[0]) == ("WARNING", "job=jobs.cleanup status=incomplete")
    assert line.endswith(" events=4 issues=0 hourly_counts=0 alerts=0")
    assert cleaned() == {**NOTHING, "events": 3}


def test_the_time_limit_holds_for_all_steps_together(app, small_batches, monkeypatch) -> None:
    for _ in range(3):
        issue_last_seen(app, EXPIRED, EXPIRED)
    clock = count(step=600)
    monkeypatch.setattr(cleanup, "monotonic", lambda: next(clock))
    with as_role("cleanup"), pytest.raises(Incomplete) as stopped:
        clean_up(NOW)
    assert stopped.value.counts == {**NOTHING, "events": 3}


def test_the_limit_is_30_minutes_and_the_batches_are_the_plans() -> None:
    assert cleanup.STOP_AFTER_SECONDS == 30 * 60 < CLEANUP.soft_limit
    assert [(step.name, step.batch) for step in STEPS] == [
        ("events", 5000), ("issues", 500), ("hourly_counts", 500), ("alerts", 500)]


def test_it_refuses_another_role(app) -> None:
    issue_last_seen(app, EXPIRED, EXPIRED)
    with pytest.raises(WrongRole), as_role("worker"):
        clean_up(NOW)
    assert (Event.objects.count(), Issue.objects.count()) == (1, 1)


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/New_York"])
def test_days_are_24_hours_in_any_session_time_zone(app, zone: str) -> None:
    """New York's clocks change inside these 90 days, so 90 of its days are an hour longer."""
    kept = issue_last_seen(app, NOW, NOW - EVENTS_KEPT)
    an_event(kept, received_at=EXPIRED)
    with connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL TIME ZONE '{zone}'")
    assert cleaned() == {**NOTHING, "events": 1}


def test_the_scheduled_task_uses_the_databases_clock_and_logs_only_numbers(lines) -> None:
    assert signature(clean_up).parameters["now"].default is None
    planted = App.objects.create(name="planted-app", display_name="Fake-Patient-Zebra-1234")
    now = timezone.now()
    issue_last_seen(planted, now, now - EVENTS_KEPT - HOUR, now - EVENTS_KEPT + HOUR)
    with logged_in_as("cleanup"):
        tasks.cleanup()
    [(level, line)] = lines()
    assert (level, line.split(" seconds=")[0]) == ("INFO", "job=jobs.cleanup status=ok")
    assert line.split(" ", 3)[3] == "events=1 issues=0 hourly_counts=0 alerts=0"
    assert Event.objects.count() == 1
