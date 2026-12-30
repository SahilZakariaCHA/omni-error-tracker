"""The alert check (step 6, D4 to D6), as the worker role. Fake data only.

Every test that expects no alert also has a matching issue that does alert in the same run. Without one, it
would pass with no rules at all.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import count

import pytest
from django.db import DatabaseError, connection
from django.utils import timezone
from psycopg.pq import TransactionStatus

from alerts.models import AlertLog, AlertRule
from config.database import WrongRole
from errors.models import App, Issue
from jobs import tasks
from jobs.alerts import RECORD_ALERTS, check_alerts
from receiver.store import REOPEN_AND_COUNT
from tests.helpers import (
    COMMITTING_APPS,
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
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
LOOK_BACK = timedelta(hours=72)
MOMENT = timedelta(microseconds=1)
PLANTED = "Fake-Patient-Zebra-1234"
_numbers = count()


@pytest.fixture
def app() -> App:
    return an_app()


def seen(app: App, first: datetime, last: datetime | None = None, **fields) -> Issue:
    fingerprint = "v1:" + sha256(str(next(_numbers)).encode()).hexdigest()
    return an_issue(app, fingerprint=fingerprint, first_seen=first, last_seen=last or first, **fields)


def checked(now: datetime | None = NOW) -> dict[str, int]:
    """One run. The database sets created_at itself, so the owner then moves it to the test's clock."""
    before = list(AlertLog.objects.values_list("id", flat=True))
    with as_role("worker"):
        result = dict(check_alerts(now))
    if now:
        AlertLog.objects.exclude(id__in=before).update(created_at=now)
    return result


def alerts(kind: str = "new_issue") -> list[tuple]:
    return list(AlertLog.objects.filter(kind=kind).order_by("id").values_list("issue", "window_start", "status"))


def new_alert(issue: Issue) -> tuple:
    return issue.id, issue.first_seen, "pending"


# New issues.

def test_a_new_issue_gives_one_pending_alert_and_running_again_gives_none(app) -> None:
    issue = seen(app, NOW - MINUTE)
    assert checked()["new_issues"] == 1
    alert = AlertLog.objects.get()
    assert (alert.issue, alert.rule, alert.kind) == (issue, AlertRule.objects.get(kind="new_issue"), "new_issue")
    assert (alert.window_start, alert.status, alert.attempts, alert.sent_at) == (issue.first_seen, "pending", 0, None)
    Issue.objects.filter(id=issue.id).update(last_seen=NOW)  # it goes on happening
    later = seen(app, NOW)
    assert checked(NOW + MINUTE)["new_issues"] == 1
    assert alerts() == [new_alert(issue), new_alert(later)]


@pytest.mark.parametrize("fields", [
    {"environment": "staging"}, {"environment": "development"}, {"status": "ignored"},
    {"status": "resolved", "resolved_at": NOW, "resolved_by": "subject-1"}],
    ids=lambda fields: next(iter(fields.values())))
def test_other_environments_and_closed_issues_give_none(app, fields: dict) -> None:
    seen(app, NOW - MINUTE, **fields)
    matching = seen(app, NOW - MINUTE)
    assert checked()["new_issues"] == 1
    assert alerts() == [new_alert(matching)]


def test_only_issues_first_seen_in_the_last_72_hours_alert(app) -> None:
    """The one that alerts happened once, 72 hours ago. After an outage it must still be announced."""
    seen(app, NOW - LOOK_BACK - MOMENT, last=NOW)
    matching = seen(app, NOW - LOOK_BACK)
    assert checked()["new_issues"] == 1
    assert alerts() == [new_alert(matching)]


def test_an_old_issue_is_not_announced_again_once_its_alert_row_is_deleted(app) -> None:
    """Alert rows are deleted after 13 months, and an active issue can be older than that (F3)."""
    old = seen(app, NOW - LOOK_BACK, last=NOW + HOUR)
    checked()
    assert alerts() == [new_alert(old)]
    AlertLog.objects.all().delete()
    matching = seen(app, NOW + HOUR)
    assert checked(NOW + HOUR)["new_issues"] == 1
    assert alerts() == [new_alert(matching)]


def test_an_apps_own_rule_decides_for_its_issues(app) -> None:
    off = AlertRule.objects.create(kind="new_issue", app=app, enabled=False, updated_by="subject-1")
    mine, matching = seen(app, NOW), seen(an_app("other-app"), NOW)
    assert checked()["new_issues"] == 1
    assert alerts() == [new_alert(matching)]
    AlertRule.objects.filter(id=off.id).update(enabled=True)
    assert checked()["new_issues"] == 1
    assert AlertLog.objects.get(issue=mine).rule == off


def test_without_a_given_time_the_databases_clock_is_used(app) -> None:
    now = timezone.now()
    seen(app, now - LOOK_BACK - MINUTE, last=now)
    matching = seen(app, now - LOOK_BACK + MINUTE, last=now)
    assert checked(None)["new_issues"] == 1
    assert alerts() == [new_alert(matching)]


def test_it_refuses_another_role(app) -> None:
    seen(app, NOW)
    with pytest.raises(WrongRole), as_role("cleanup"):
        check_alerts(NOW)
    assert alerts() == []
    assert checked()["new_issues"] == 1


# Regressions, and their cooldown of 24 hours.

def regressed(app: App, at: datetime) -> Issue:
    """An old issue that has come back."""
    return seen(app, NOW - timedelta(days=30), at, regressed_at=at)


def comes_back(issue: Issue, at: datetime) -> None:
    Issue.objects.filter(id=issue.id).update(status="unresolved", regressed_at=at, last_seen=at)


def test_a_regression_gives_one_pending_alert_and_running_again_gives_none(app) -> None:
    issue = regressed(app, NOW - MINUTE)
    assert checked() == {"new_issues": 0, "regressions": 1, "suppressed": 0}
    alert = AlertLog.objects.get()
    assert (alert.issue, alert.rule, alert.kind) == (issue, AlertRule.objects.get(kind="regression"), "regression")
    assert (alert.window_start, alert.status, alert.attempts, alert.sent_at) == (NOW - MINUTE, "pending", 0, None)
    later = regressed(app, NOW)
    assert checked(NOW + MINUTE) == {"new_issues": 0, "regressions": 1, "suppressed": 0}
    assert alerts("regression") == [(issue.id, NOW - MINUTE, "pending"), (later.id, NOW, "pending")]


@pytest.mark.parametrize("fields", [
    {"environment": "staging"}, {"status": "ignored"},
    {"status": "resolved", "resolved_at": NOW, "resolved_by": "subject-1"}],
    ids=lambda fields: next(iter(fields.values())))
def test_a_regression_elsewhere_or_closed_again_gives_none(app, fields: dict) -> None:
    Issue.objects.filter(id=regressed(app, NOW).id).update(**fields)
    matching = regressed(app, NOW)
    assert checked()["regressions"] == 1
    assert alerts("regression") == [(matching.id, NOW, "pending")]


def test_only_regressions_in_the_last_72_hours_alert(app) -> None:
    Issue.objects.filter(id=regressed(app, NOW - LOOK_BACK - MOMENT).id).update(last_seen=NOW)
    matching = regressed(app, NOW - LOOK_BACK)
    assert checked()["regressions"] == 1
    assert alerts("regression") == [(matching.id, NOW - LOOK_BACK, "pending")]


def test_an_apps_disabled_regression_rule_leaves_its_new_issues_alone(app) -> None:
    AlertRule.objects.create(kind="regression", app=app, enabled=False, updated_by="subject-1")
    regressed(app, NOW)
    seen(app, NOW)
    matching = regressed(an_app("other-app"), NOW)
    assert checked() == {"new_issues": 1, "regressions": 1, "suppressed": 0}
    assert alerts("regression") == [(matching.id, NOW, "pending")]


@pytest.mark.parametrize(("gap", "status"), [(24 * HOUR - MOMENT, "suppressed"), (24 * HOUR, "pending")])
def test_a_second_regression_is_suppressed_until_the_cooldown_ends(app, gap: timedelta, status: str) -> None:
    issue = regressed(app, NOW)
    checked()
    again = NOW + gap
    comes_back(issue, again)
    matching = regressed(app, again)
    assert checked(again)["suppressed"] == (status == "suppressed")
    assert sorted(alerts("regression")) == [(issue.id, NOW, "pending"), (issue.id, again, status),
                                            (matching.id, again, "pending")]
    assert checked(again) == {"new_issues": 0, "regressions": 0, "suppressed": 0}


def test_a_regression_alerted_late_still_gets_its_full_cooldown(app) -> None:
    """After a 30-hour outage. The cooldown runs from the alert, not from the regression."""
    issue = regressed(app, NOW - 30 * HOUR)
    checked()
    for hours, status in ((23, "suppressed"), (24, "pending")):
        comes_back(issue, NOW + hours * HOUR)
        checked(NOW + hours * HOUR)
        assert alerts("regression")[-1] == (issue.id, NOW + hours * HOUR, status)


def test_a_suppressed_alert_does_not_restart_the_cooldown(app) -> None:
    issue = regressed(app, NOW)
    checked()
    for hours, status in ((20, "suppressed"), (25, "pending")):
        comes_back(issue, NOW + hours * HOUR)
        checked(NOW + hours * HOUR)
        assert alerts("regression")[-1] == (issue.id, NOW + hours * HOUR, status)


@pytest.mark.parametrize("sent", ["sent", "failed"])
def test_an_alert_that_was_sent_or_failed_starts_the_cooldown_too(app, sent: str) -> None:
    issue = regressed(app, NOW)
    checked()
    AlertLog.objects.update(status=sent)
    comes_back(issue, NOW + HOUR)
    matching = regressed(app, NOW + HOUR)
    assert checked(NOW + HOUR) == {"new_issues": 0, "regressions": 1, "suppressed": 1}
    assert AlertLog.objects.get(issue=matching).status == "pending"


def test_an_alert_of_another_kind_starts_no_cooldown(app) -> None:
    issue = seen(app, NOW)
    checked()
    comes_back(issue, NOW + HOUR)
    assert checked(NOW + HOUR) == {"new_issues": 0, "regressions": 1, "suppressed": 0}
    assert alerts() == [new_alert(issue)]


def test_an_apps_own_cooldown_is_used(app) -> None:
    AlertRule.objects.create(kind="regression", app=app, cooldown_hours=2, updated_by="subject-1")
    mine, other = regressed(app, NOW), regressed(an_app("other-app"), NOW)
    checked()
    for issue in (mine, other):
        comes_back(issue, NOW + 2 * HOUR)
    assert checked(NOW + 2 * HOUR) == {"new_issues": 0, "regressions": 1, "suppressed": 1}
    assert sorted(alerts("regression")[2:]) == [(mine.id, NOW + 2 * HOUR, "pending"),
                                                (other.id, NOW + 2 * HOUR, "suppressed")]


def test_the_longest_cooldown_the_column_holds_does_not_fail_the_run(app) -> None:
    """2**31 - 1 hours before now is a date Postgres can't hold."""
    AlertRule.objects.filter(kind="regression").update(cooldown_hours=2**31 - 1)
    issue = regressed(app, NOW)
    checked()
    comes_back(issue, NOW + HOUR)
    assert checked(NOW + HOUR) == {"new_issues": 0, "regressions": 0, "suppressed": 1}


def test_without_a_given_time_the_cooldown_uses_the_databases_clock(app) -> None:
    now = timezone.now()
    issue, matching = regressed(app, now), regressed(app, now)
    checked(None)
    AlertLog.objects.filter(issue=matching).update(created_at=now - 24 * HOUR - MINUTE)
    for each in (issue, matching):
        comes_back(each, now + MOMENT)
    assert checked(None) == {"new_issues": 0, "regressions": 1, "suppressed": 1}
    assert AlertLog.objects.get(issue=matching, window_start=now + MOMENT).status == "pending"


# Both kinds. An issue can appear, be resolved and come back before any check has run.

def back_before_the_check(app: App) -> Issue:
    return seen(app, NOW - 2 * HOUR, NOW - HOUR, regressed_at=NOW - HOUR)


def one_email_for(issue: Issue) -> bool:
    return (alerts() == [new_alert(issue)]
            and alerts("regression") == [(issue.id, issue.regressed_at, "suppressed")])


def test_an_issue_that_came_back_before_its_first_alert_gives_one_pending_alert(app) -> None:
    issue = back_before_the_check(app)
    assert checked() == {"new_issues": 1, "regressions": 0, "suppressed": 1}
    assert one_email_for(issue)
    assert checked(NOW + MINUTE) == {"new_issues": 0, "regressions": 0, "suppressed": 0}


def test_a_failure_saves_neither_alert(app) -> None:
    """The regression's insert fails, after the new issue's. The next run then records both."""
    issue = back_before_the_check(app)
    with connection.cursor() as cursor:
        cursor.execute("""CREATE FUNCTION refuse_alert() RETURNS trigger LANGUAGE plpgsql
                          AS $$ BEGIN RAISE EXCEPTION 'refused'; END $$""")
        cursor.execute("""CREATE TRIGGER refuse_regressions BEFORE INSERT ON alert_log FOR EACH ROW
                          WHEN (NEW.kind = 'regression') EXECUTE FUNCTION refuse_alert()""")
    with logged_in_as("worker"), pytest.raises(DatabaseError, match="refused"):
        check_alerts(NOW)
    assert not AlertLog.objects.exists()
    with connection.cursor() as cursor:
        cursor.execute("DROP TRIGGER refuse_regressions ON alert_log")
    assert checked() == {"new_issues": 1, "regressions": 0, "suppressed": 1}
    assert one_email_for(issue)


def test_with_the_new_issue_rule_off_the_regression_alerts(app) -> None:
    AlertRule.objects.create(kind="new_issue", app=app, enabled=False, updated_by="subject-1")
    issue = back_before_the_check(app)
    assert checked() == {"new_issues": 0, "regressions": 1, "suppressed": 0}
    assert (alerts(), alerts("regression")) == ([], [(issue.id, NOW - HOUR, "pending")])


def test_a_new_issue_alert_that_was_itself_suppressed_holds_nothing_back(app) -> None:
    issue = back_before_the_check(app)
    AlertLog.objects.create(issue=issue, kind="new_issue", window_start=issue.first_seen, status="suppressed")
    assert checked() == {"new_issues": 0, "regressions": 1, "suppressed": 0}


def test_when_it_comes_back_again_an_hour_later_that_alerts(app) -> None:
    issue = back_before_the_check(app)
    checked()
    comes_back(issue, NOW + HOUR)
    assert checked(NOW + HOUR) == {"new_issues": 0, "regressions": 1, "suppressed": 0}
    assert alerts("regression") == [(issue.id, NOW - HOUR, "suppressed"), (issue.id, NOW + HOUR, "pending")]


@pytest.mark.parametrize(("after", "status"), [(-MOMENT, "pending"), (0 * MOMENT, "suppressed")])
def test_only_a_new_issue_alert_made_at_or_after_the_return_holds_it_back(app, after: timedelta, status: str) -> None:
    """The first is an ordinary regression, announced as new long ago."""
    issue = regressed(app, NOW)
    AlertLog.objects.create(issue=issue, kind="new_issue", window_start=issue.first_seen, status="sent")
    AlertLog.objects.update(created_at=NOW + after)
    checked()
    assert alerts("regression") == [(issue.id, NOW, status)]


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_a_report_that_commits_as_the_check_runs_gives_one_pending_alert(default_rules) -> None:
    """The report brings back an issue that no check has announced, and its transaction is still open as a check starts.

    It commits right after the check's first insert. With a second insert to follow, that one would see the report
    and the first would not: the regression would alert, and the next run would announce the same report as new.
    """
    before = timezone.now() - HOUR
    issue = seen(an_app(), before, status="resolved", resolved_at=before, resolved_by="subject-1")
    with session_as("receiver") as report:
        report.execute(REOPEN_AND_COUNT, [issue.id])

        def commit_after_the_first_insert(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "INSERT INTO alert_log" in sql:
                report.commit()
            return result

        with logged_in_as("worker"), connection.execute_wrapper(commit_after_the_first_insert):
            check_alerts()
        assert report.info.transaction_status == TransactionStatus.IDLE
    with logged_in_as("worker"):
        check_alerts()
    issue.refresh_from_db()
    assert one_email_for(issue)


def test_the_scheduled_task_records_alerts_and_logs_only_numbers(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    seen(App.objects.create(name="planted-app", display_name=PLANTED), timezone.now(), error_type=PLANTED)
    now = timezone.now()
    planted = App.objects.get(name="planted-app")
    again = regressed(planted, now)
    AlertLog.objects.create(issue=again, kind="regression", window_start=now - HOUR)
    regressed(planted, now)
    with logged_in_as("worker"):
        tasks.alert_check()
    assert (len(alerts()), len(alerts("regression"))) == (1, 3)
    [line] = [record.getMessage() for record in caplog.records if record.name == "jobs"]
    assert line.startswith("job=jobs.alert_check status=ok seconds=")
    assert line.endswith(" new_issues=1 regressions=1 suppressed=1")
    assert PLANTED not in caplog.text
    assert "planted-app" not in caplog.text


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
@pytest.mark.parametrize(("make", "kind", "one"), [(seen, "new_issue", (1, 0, 0)), (regressed, "regression", (0, 1, 0))],
                         ids=["new_issue", "regression"])
def test_two_runs_at_once_record_an_alert_once(make, kind: str, one: tuple) -> None:
    """With the job's lock bypassed. The first run's insert is held uncommitted until the second waits for it."""
    app = an_app()
    issue = make(app, NOW)
    with ThreadPoolExecutor(1) as pool, session_as("worker") as first:
        assert first.execute(RECORD_ALERTS, {"now": NOW}).fetchone() == one
        only_the_second_sees = make(app, NOW)

        def second_run() -> tuple[int, ...]:
            with logged_in_as("worker"):
                return tuple(check_alerts(NOW).values())

        second = in_its_own_session(pool, second_run)
        wait_until_blocked_by(first.info.backend_pid)
        assert not second.done()
        first.commit()
        assert second.result(timeout=10) == one
    assert AlertLog.objects.count() == 2
    assert {(alert[0], alert[2]) for alert in alerts(kind)} == {(issue.id, "pending"), (only_the_second_sees.id, "pending")}
