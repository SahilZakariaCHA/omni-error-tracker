"""Which alert rule applies to an issue (step 6, D4), and the fixture that puts the default rules back. Fake data only."""

import pytest
from django.db import connection

from alerts.models import ALERT_KINDS, AlertRule
from jobs.alerts import RULE_FOR_ISSUE
from tests.helpers import COMMITTING_APPS, an_app, an_issue, as_role

THRESHOLDS = {"spike_multiplier": 3, "spike_min_count": 10}


def a_rule(kind: str, **fields) -> AlertRule:
    return AlertRule.objects.create(kind=kind, updated_by="subject-1",
                                    **{**(THRESHOLDS if kind == "spike" else {}), **fields})


def rules_for(kind: str) -> dict[int, int]:
    """Each issue with an enabled rule, and that rule's ID, as the jobs' own SQL finds them."""
    with as_role("worker") as cursor:
        cursor.execute(f"SELECT i.id, rule.id FROM issues i {RULE_FOR_ISSUE}", {"kind": kind})
        rows = cursor.fetchall()
    assert len(rows) == len(dict(rows))  # never two rules for one issue
    return dict(rows)


@pytest.fixture
def general(default_rules) -> dict[str, int]:
    return dict(AlertRule.objects.values_list("kind", "id"))


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ALERT_KINDS)
def test_an_apps_own_rule_wins_for_that_app_only(general, kind: str) -> None:
    mine, other = an_issue(an_app()), an_issue(an_app("other-app"))
    assert rules_for(kind) == {mine.id: general[kind], other.id: general[kind]}
    own = a_rule(kind, app=mine.app)
    assert rules_for(kind) == {mine.id: own.id, other.id: general[kind]}


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ALERT_KINDS)
def test_an_apps_disabled_rule_switches_that_alert_off_for_that_app_only(general, kind: str) -> None:
    mine, other = an_issue(an_app()), an_issue(an_app("other-app"))
    a_rule(kind, app=mine.app, enabled=False)
    assert rules_for(kind) == {other.id: general[kind]}
    for another in set(ALERT_KINDS) - {kind}:
        assert rules_for(another) == {mine.id: general[another], other.id: general[another]}


@pytest.mark.django_db
def test_an_apps_own_rule_applies_while_the_general_one_is_disabled(general) -> None:
    mine = an_issue(an_app())
    an_issue(an_app("other-app"))
    AlertRule.objects.filter(kind="new_issue").update(enabled=False)
    own = a_rule("new_issue", app=mine.app)
    assert rules_for("new_issue") == {mine.id: own.id}


@pytest.mark.django_db
def test_a_rule_covers_its_own_environment_only(general) -> None:
    app = an_app()
    production, staging = an_issue(app), an_issue(app, environment="staging")
    assert rules_for("new_issue") == {production.id: general["new_issue"]}
    own = a_rule("new_issue", app=app, environment="staging", enabled=False)
    assert rules_for("new_issue") == {production.id: general["new_issue"]}
    AlertRule.objects.filter(id=own.id).update(enabled=True)
    assert rules_for("new_issue") == {production.id: general["new_issue"], staging.id: own.id}


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_the_fixture_puts_the_rules_back_after_a_committing_test(request) -> None:
    """Such a test ends with every table of its apps emptied, as here."""
    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE alert_rules, alert_log")
    assert not AlertRule.objects.exists()
    request.getfixturevalue("default_rules")
    assert AlertRule.objects.count() == 3


@pytest.mark.django_db
def test_the_fixture_leaves_rules_that_are_already_there(default_rules) -> None:
    before = list(AlertRule.objects.order_by("id").values())
    default_rules()
    assert list(AlertRule.objects.order_by("id").values()) == before
    assert len(before) == 3


@pytest.mark.django_db
def test_the_fixture_fails_if_there_are_other_rules_too(default_rules) -> None:
    a_rule("new_issue", environment="staging")
    with pytest.raises(AssertionError):
        default_rules()
