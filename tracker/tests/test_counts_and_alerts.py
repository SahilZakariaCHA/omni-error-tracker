"""Phase 4: hourly counts, alert rules and the alert log."""

import pytest
from django.db import connection

from alerts.models import ALERT_KINDS, ALERT_STATUSES, AlertLog, AlertRule
from errors.models import IssueHourlyCount

from .helpers import an_app, an_issue, refused

pytestmark = pytest.mark.django_db
HOUR = "2026-12-21T10:00:00Z"


@pytest.fixture(autouse=True)
def no_default_rules() -> None:
    """Migration 0004 adds three rules. Left here, a new rule could be refused as the second of its kind,
    and a test for a bad threshold would pass without checking it."""
    AlertRule.objects.all().delete()


def a_count(**fields) -> IssueHourlyCount:
    values = {"hour": HOUR, "count": 1, **fields}
    if "issue" not in values:
        values["issue"] = an_issue(an_app())
    return IssueHourlyCount.objects.create(**values)


def test_one_count_per_issue_and_hour() -> None:
    issue = a_count().issue
    assert refused(lambda: a_count(issue=issue))
    a_count(issue=issue, hour="2026-12-21T11:00:00Z")


@pytest.mark.parametrize("hour", ["2026-12-21T10:30:00Z", "2026-12-21T10:00:01Z", "2026-12-21T10:00:00.001Z"])
def test_hour_must_be_on_the_hour(hour: str) -> None:
    assert refused(lambda: a_count(hour=hour))


def test_on_the_hour_holds_in_any_session_time_zone() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL TIME ZONE 'Asia/Kolkata'")
    issue = a_count(hour="2026-12-21T10:00:00Z").issue  # 15:30 in the session's zone
    a_count(issue=issue, hour="2026-12-21T16:30:00+05:30")  # 11:00 UTC
    assert refused(lambda: a_count(issue=issue, hour="2026-12-21T17:00:00+05:30"))  # 11:30 UTC


def test_count_cannot_be_negative() -> None:
    assert refused(lambda: a_count(count=-1))


def a_rule(**fields) -> AlertRule:
    values = {"kind": "new_issue", "updated_by": "subject-1", **fields}
    return AlertRule.objects.create(**values)


def test_alert_kinds_and_statuses() -> None:
    assert set(ALERT_KINDS) == {"new_issue", "regression", "spike"}
    assert set(ALERT_STATUSES) == {"pending", "sent", "failed", "suppressed"}


def test_rule_defaults() -> None:
    rule = AlertRule.objects.get(pk=a_rule().pk)
    assert (rule.app_id, rule.environment, rule.enabled) == (None, "production", True)
    assert rule.cooldown_hours > 0


@pytest.mark.parametrize("kind", ["new", "spikes", ""])
def test_unknown_rule_kind_is_refused(kind: str) -> None:
    assert refused(lambda: a_rule(kind=kind))


def test_rule_environment_is_checked() -> None:
    assert refused(lambda: a_rule(environment="prod"))


@pytest.mark.parametrize(
    "fields",
    [{"spike_multiplier": 0, "spike_min_count": 10}, {"spike_multiplier": 3, "spike_min_count": 0},
     {"spike_multiplier": -1, "spike_min_count": 10}, {"cooldown_hours": 0}],
)
def test_thresholds_must_be_positive(fields: dict) -> None:
    assert refused(lambda: a_rule(kind="spike", **{"spike_multiplier": 3, "spike_min_count": 10, **fields}))


@pytest.mark.parametrize("fields", [{}, {"spike_multiplier": 3}, {"spike_min_count": 10}])
def test_a_spike_rule_needs_both_thresholds(fields: dict) -> None:
    assert refused(lambda: a_rule(kind="spike", **fields))


def test_a_complete_spike_rule_for_one_app() -> None:
    a_rule(kind="spike", app=an_app(), spike_multiplier=3, spike_min_count=10)


@pytest.mark.parametrize("for_one_app", [False, True])
def test_one_rule_per_kind_app_and_environment(for_one_app: bool) -> None:
    app = an_app() if for_one_app else None
    a_rule(app=app)
    assert refused(lambda: a_rule(app=app))
    assert refused(lambda: a_rule(app=app, enabled=False))
    a_rule(app=app, kind="regression")
    a_rule(app=app, environment="staging")
    a_rule(app=None if for_one_app else an_app())  # an app's own rule stands beside the general one
    a_rule(app=an_app("other-app"))


def an_alert(**fields) -> AlertLog:
    values = {"kind": "new_issue", "window_start": HOUR, **fields}
    if "issue" not in values:
        values["issue"] = an_issue(an_app())
    return AlertLog.objects.create(**values)


def test_one_alert_per_issue_kind_and_window() -> None:
    issue = an_alert().issue
    assert refused(lambda: an_alert(issue=issue))
    an_alert(issue=issue, kind="regression")
    an_alert(issue=issue, window_start="2026-12-21T11:00:00Z")


def test_alert_defaults() -> None:
    alert = AlertLog.objects.get(pk=an_alert().pk)
    assert (alert.status, alert.attempts, alert.sent_at) == ("pending", 0, None)
    assert alert.created_at is not None


@pytest.mark.parametrize("fields", [{"status": "done"}, {"kind": "other"}, {"attempts": -1}])
def test_bad_alert_values_are_refused(fields: dict) -> None:
    assert refused(lambda: an_alert(**fields))


def test_an_alert_outlives_its_issue() -> None:
    """The database empties the alert's issue itself, so cleanup deletes issues in one statement."""
    alert = an_alert(rule=a_rule())
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM issues WHERE id = %s", [alert.issue_id])
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    alert.refresh_from_db()
    assert alert.issue_id is None
    assert alert.kind == "new_issue"


def test_hourly_counts_go_with_their_issue() -> None:
    count = a_count()
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM issues WHERE id = %s", [count.issue_id])
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert not IssueHourlyCount.objects.exists()
