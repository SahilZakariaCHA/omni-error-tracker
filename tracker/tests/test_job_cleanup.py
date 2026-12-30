"""The retention cleanup (step 6, phases 7a and 7b), as the cleanup role. Fake data only."""

import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from inspect import signature
from itertools import count
from types import SimpleNamespace

import pytest
from django.core.management import CommandError, call_command
from django.db import DataError, connection, transaction
from django.utils import timezone

from alerts.models import AlertLog
from config.database import WrongRole
from errors.models import App, Event, Issue, IssueHourlyCount
from jobs import cleanup, tasks
from jobs.cleanup import STEPS, clean_up, would_delete
from jobs.runner import Incomplete, run
from jobs.schedule import CLEANUP
from receiver import store
from tests.helpers import (
    COMMITTING_APPS,
    FRAMES,
    an_app,
    an_audit_row,
    an_event,
    an_export,
    an_issue,
    as_role,
    backend_pid,
    in_its_own_session,
    logged_in_as,
    session_as,
    wait_until_blocked_by,
)
from tests.receiver_support import a_key
from tests.test_receiver_write import contract, key_info, report_of, write

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 21, 3, 15, tzinfo=UTC)
MOMENT = timedelta(microseconds=1)
HOUR = timedelta(hours=1)
DAY = timedelta(hours=24)
EVENTS_KEPT, COUNTS_KEPT, ALERTS_KEPT = 90 * DAY, 395 * DAY, 395 * DAY
EXPIRED = NOW - EVENTS_KEPT - MOMENT
TABLES = ("events", "issues", "hourly_counts", "alerts")
NOTHING = {**dict.fromkeys(TABLES, 0), "skipped": 0}
ONE_OF_EACH = {**NOTHING, **dict.fromkeys(TABLES, 1)}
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
    assert cleaned(now) == {**NOTHING, "events": 5, "hourly_counts": 3, "alerts": 1}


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
    assert cleaned() == ONE_OF_EACH
    assert {table: contents(table) for table in UNTOUCHABLE} == before


def test_every_batch_is_deleted(app, small_batches) -> None:
    now = NOW.replace(minute=0)
    live = issue_last_seen(app, now, *[EXPIRED - HOUR] * 5, now)
    for n in range(5):
        issue_last_seen(app, EXPIRED - HOUR)
        IssueHourlyCount.objects.create(issue=live, hour=now - COUNTS_KEPT - (n + 1) * HOUR, count=1)
        an_alert(live, now - ALERTS_KEPT - (n + 1) * HOUR)
    assert cleaned(now) == {**NOTHING, **dict.fromkeys(TABLES, 5)}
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
    assert line.endswith(" events=4 issues=0 hourly_counts=0 alerts=0 skipped=0")
    assert cleaned() == {**NOTHING, "events": 3}


def test_the_time_limit_holds_for_all_steps_together(app, small_batches, monkeypatch) -> None:
    for _ in range(3):
        issue_last_seen(app, EXPIRED, EXPIRED)
    clock = count(step=600)
    monkeypatch.setattr(cleanup, "monotonic", lambda: next(clock))
    with as_role("cleanup"), pytest.raises(Incomplete) as stopped:
        clean_up(NOW)
    assert stopped.value.counts == {**NOTHING, "events": 3}


@pytest.mark.parametrize("out_of_time", [False, True])
def test_a_step_that_fails_does_not_stop_the_steps_after_it(app, lines, monkeypatch, out_of_time: bool) -> None:
    """Or a query that fails every day would keep every other table from ever being cleaned. The run still fails."""
    issue_last_seen(app, NOW, EXPIRED)
    issue_last_seen(app, EXPIRED)
    highest = cleanup._highest

    def events_fail(step, values) -> int:
        if step.name == "events":
            raise DataError
        return highest(step, values)

    monkeypatch.setattr(cleanup, "_highest", events_fail)
    if out_of_time:
        monkeypatch.setattr(cleanup, "STOP_AFTER_SECONDS", 0)
    with logged_in_as("cleanup"), pytest.raises(DataError):
        run(CLEANUP, lambda: clean_up(NOW))
    assert (Event.objects.count(), Issue.objects.count()) == (1, 2 if out_of_time else 1)
    assert [line.split(" seconds=")[0] for _, line in lines()] == ["job=jobs.cleanup status=failed"]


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
    assert line.split(" ", 3)[3] == "events=1 issues=0 hourly_counts=0 alerts=0 skipped=0"
    assert Event.objects.count() == 1


# Locked issues, on two real connections. The receiver uses the database's clock, so these tests do too.

committing = pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)


def long_ago() -> datetime:
    return timezone.now() - EVENTS_KEPT - DAY


def scheduled_run() -> None:
    with logged_in_as("cleanup"):
        run(CLEANUP, clean_up)


def results(line: str) -> str:
    return line.split(" ", 1)[1].split(" seconds=")[0] + " " + line.split(" ", 3)[3]


@committing
def test_an_expired_issue_that_comes_back_while_cleanup_waits_stays(app, lines) -> None:
    """The batch was chosen before the report. Only the cutoff in the delete itself can spare the issue."""
    issues = [issue_last_seen(app, long_ago()) for _ in range(5)]
    back = issues[2]
    with ThreadPoolExecutor(1) as pool, session_as("receiver") as receiver:
        receiver.execute(store.LOCK_ISSUE, [app.id, back.environment, back.fingerprint])
        cleaning = in_its_own_session(pool, scheduled_run)
        wait_until_blocked_by(receiver.info.backend_pid)
        receiver.execute(store.INSERT_EVENT, [back.id, app.id, back.environment, uuid.uuid4(), None, "/sample/<id>",
                                              json.dumps(FRAMES), timezone.now(), False])
        receiver.execute(store.COUNT_EVENT, [back.id])
        receiver.commit()
        cleaning.result(timeout=20)
    assert left(Issue) == {back.id}
    assert Event.objects.get().issue_id == back.id
    assert [results(line) for _, line in lines()] == [
        "status=ok events=0 issues=4 hourly_counts=0 alerts=0 skipped=0"]


@committing
@pytest.mark.parametrize(("setting", "milliseconds"), [("LOCK_TIMEOUT_MS", 200), ("STATEMENT_TIMEOUT_MS", 500)])
def test_a_batch_that_stays_locked_is_skipped_and_every_other_one_goes(
        app, small_batches, lines, monkeypatch, setting: str, milliseconds: int) -> None:
    """Many short waits can also add up to the statement's own timeout. The next run deletes the rest."""
    monkeypatch.setattr(cleanup, setting, milliseconds)
    issues = [issue_last_seen(app, long_ago()) for _ in range(7)]
    with ThreadPoolExecutor(1) as pool, session_as("receiver") as receiver:
        receiver.execute(store.LOCK_ISSUE, [app.id, "production", issues[3].fingerprint])
        in_its_own_session(pool, scheduled_run).result(timeout=20)
        assert left(Issue) == {issues[2].id, issues[3].id}
        receiver.rollback()
    scheduled_run()
    assert left(Issue) == set()
    assert [results(line) for _, line in lines()] == [
        "status=ok events=0 issues=5 hourly_counts=0 alerts=0 skipped=1",
        "status=ok events=0 issues=2 hourly_counts=0 alerts=0 skipped=0"]


def expired_issue_of(report: dict) -> tuple:
    """The report's key, and an expired issue with the same fingerprint."""
    key = key_info()
    fingerprint = contract().fingerprint(contract().scrub(report)[0])
    return key, an_issue(App.objects.get(), fingerprint=fingerprint, first_seen=long_ago(), last_seen=long_ago())


def assert_stored_as_a_new_issue(old: Issue) -> None:
    stored = Issue.objects.get()
    assert (stored.id != old.id, stored.event_count, Event.objects.get().issue_id) == (True, 1, stored.id)


@committing
def test_a_report_that_arrives_during_the_delete_waits_and_is_stored(monkeypatch) -> None:
    """The delete is held open until the receiver is seen waiting for it. Its insert then finds no issue, and adds one."""
    report = report_of("good/request.json")
    key, old = expired_issue_of(report)
    delete, writing = cleanup._delete, []

    def held_open(*arguments) -> int:
        with transaction.atomic():
            gone = delete(*arguments)
            writing.append(in_its_own_session(pool, lambda: write(key, report)))
            wait_until_blocked_by(backend_pid())
            return gone

    monkeypatch.setattr(cleanup, "_delete", held_open)
    with ThreadPoolExecutor(1) as pool, logged_in_as("cleanup"):
        assert clean_up() == {**NOTHING, "issues": 1}
        assert writing[0].result(timeout=10)
    assert_stored_as_a_new_issue(old)


@committing
def test_a_report_that_loses_the_race_is_stored_by_its_retry(monkeypatch) -> None:
    """The issue goes after the receiver's insert found it, and before the receiver locks it."""
    report = report_of("good/request.json")
    key, old = expired_issue_of(report)
    real_cursor = store._cursor

    @contextmanager
    def cursor_that_cleanup_overtakes():
        with real_cursor() as cursor:
            def execute(query: str, params: list) -> None:
                if query == store.LOCK_ISSUE:
                    in_its_own_session(pool, scheduled_run).result(timeout=10)
                cursor.execute(query, params)

            yield SimpleNamespace(execute=execute, fetchone=cursor.fetchone)

    with ThreadPoolExecutor(1) as pool, monkeypatch.context() as patch:
        patch.setattr(store, "_cursor", cursor_that_cleanup_overtakes)
        with pytest.raises(store.Unavailable, match="^IssueGone "):
            write(key, report)
    assert (Issue.objects.count(), Event.objects.count()) == (0, 0)
    assert write(key, report)
    assert_stored_as_a_new_issue(old)


@committing
def test_a_report_for_a_batch_that_waits_is_stored_within_the_receivers_own_limit() -> None:
    """Cleanup waits for the second issue while it holds the first. A report for the first must not wait past 3 seconds."""
    report = report_of("good/request.json")
    key, _ = expired_issue_of(report)
    second = issue_last_seen(App.objects.get(), long_ago())
    with ThreadPoolExecutor(1) as pool, session_as("receiver") as other:
        other.execute(store.LOCK_ISSUE, [second.app_id, second.environment, second.fingerprint])
        cleaning = in_its_own_session(pool, scheduled_run)
        wait_until_blocked_by(other.info.backend_pid)
        assert write(key, report)
        cleaning.result(timeout=20)
    assert Event.objects.count() == 1


# The dry run.

def one_of_each(app: App, now: datetime) -> None:
    """Something to delete from every table and something to keep. One issue's events have all expired but are still there."""
    live = issue_last_seen(app, now, now - EVENTS_KEPT - HOUR, now)
    issue_last_seen(app, now - EVENTS_KEPT - HOUR, now - EVENTS_KEPT - HOUR, now - EVENTS_KEPT - HOUR)
    issue_last_seen(app, now - EVENTS_KEPT - HOUR)
    issue_last_seen(app, now - EVENTS_KEPT - HOUR, now - EVENTS_KEPT + HOUR)
    for age in (COUNTS_KEPT + HOUR, DAY):
        IssueHourlyCount.objects.create(issue=live, hour=now - age, count=1)
        an_alert(live, now - age)


@committing
def test_the_dry_run_deletes_nothing_and_its_numbers_are_the_real_runs(app) -> None:
    now = NOW.replace(minute=0)
    one_of_each(app, now)
    before = {model: left(model) for model in (Event, Issue, IssueHourlyCount, AlertLog)}
    with logged_in_as("cleanup"):
        expected = would_delete(now)
    assert {model: left(model) for model in before} == before
    assert expected == {"events": 3, "issues": 2, "hourly_counts": 1, "alerts": 1}
    with logged_in_as("cleanup"):
        assert clean_up(now) == {**expected, "skipped": 0}


@committing
def test_the_dry_runs_hourly_counts_include_those_that_go_with_their_issue(app) -> None:
    """The role can't read which issue a count belongs to, so it can't leave them out. The rows that go are the same."""
    now = NOW.replace(minute=0)
    issue = issue_last_seen(app, now - EVENTS_KEPT - HOUR)
    IssueHourlyCount.objects.create(issue=issue, hour=now - COUNTS_KEPT - HOUR, count=1)
    with logged_in_as("cleanup"):
        assert would_delete(now)["hourly_counts"] == 1
        assert clean_up(now) == {**NOTHING, "issues": 1}
    assert not IssueHourlyCount.objects.exists()


@pytest.mark.django_db(transaction=True, available_apps=[*COMMITTING_APPS, "jobs"])
def test_the_command_prints_the_dry_run(app, capsys) -> None:
    one_of_each(app, timezone.now().replace(minute=0, second=0, microsecond=0))
    before = left(Event)
    with logged_in_as("cleanup"):
        call_command("cleanup_reports", "--dry-run")
    printed = capsys.readouterr().out
    assert [line.split()[:2] for line in printed.splitlines() if line.startswith("  ")] == [
        ["events", "3"], ["issues", "2"], ["hourly_counts", "1"], ["alerts", "1"]]
    assert left(Event) == before


@pytest.mark.django_db(transaction=True, available_apps=[*COMMITTING_APPS, "jobs"])
def test_the_command_does_nothing_without_dry_run_or_as_another_role(app) -> None:
    issue_last_seen(app, long_ago(), long_ago())
    with logged_in_as("cleanup"), pytest.raises(CommandError, match="--dry-run"):
        call_command("cleanup_reports")
    with logged_in_as("worker"), pytest.raises(CommandError, match="WrongRole"):
        call_command("cleanup_reports", "--dry-run")
    assert (Event.objects.count(), Issue.objects.count()) == (1, 1)
