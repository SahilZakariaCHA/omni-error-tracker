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
from django.utils import timezone

from alerts.models import AlertLog, AlertRule
from config.database import WrongRole
from errors.models import App, Issue
from jobs import tasks
from jobs.alerts import NEW_ISSUES, check_alerts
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


def test_the_scheduled_task_records_alerts_and_logs_only_numbers(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    seen(App.objects.create(name="planted-app", display_name=PLANTED), timezone.now(), error_type=PLANTED)
    with logged_in_as("worker"):
        tasks.alert_check()
    assert len(alerts()) == 1
    [line] = [record.getMessage() for record in caplog.records if record.name == "jobs"]
    assert line.startswith("job=jobs.alert_check status=ok seconds=")
    assert " new_issues=1" in line
    assert PLANTED not in caplog.text
    assert "planted-app" not in caplog.text


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_two_runs_at_once_record_an_issue_once() -> None:
    """With the job's lock bypassed. The first run's insert is held uncommitted until the second waits for it."""
    app = an_app()
    issue = seen(app, NOW)
    with ThreadPoolExecutor(1) as pool, session_as("worker") as first:
        assert first.execute(NEW_ISSUES, {"kind": "new_issue", "now": NOW}).rowcount == 1
        only_the_second_sees = seen(app, NOW)

        def second_run() -> dict[str, int]:
            with logged_in_as("worker"):
                return dict(check_alerts(NOW))

        second = in_its_own_session(pool, second_run)
        wait_until_blocked_by(first.info.backend_pid)
        assert not second.done()
        first.commit()
        assert second.result(timeout=10)["new_issues"] == 1
    assert sorted(alerts()) == [new_alert(issue), new_alert(only_the_second_sees)]
