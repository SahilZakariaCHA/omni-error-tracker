"""The database helper every service shares: its role check, its timeout and its safe error text."""

import pytest
from django.conf import settings
from django.db import DatabaseError, IntegrityError, OperationalError, connection

from config.database import WrongRole, describe, role_cursor
from receiver import store
from tests.helpers import COMMITTING_APPS, ROLES, as_role

PLANTED = "Jane Testpatient"
TIMEOUT_MS = 4321


def current_timeout_ms(cursor) -> int:
    cursor.execute("SELECT setting::int FROM pg_settings WHERE name = 'statement_timeout'")
    return cursor.fetchone()[0]


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["receiver", "worker", "cleanup"])
def test_the_right_role_gets_a_cursor(role: str) -> None:
    with as_role(role), role_cursor(role, timeout_ms=TIMEOUT_MS) as cursor:
        cursor.execute("SELECT current_user")
        assert cursor.fetchone()[0] == ROLES[role]


@pytest.mark.django_db
@pytest.mark.parametrize(("wanted", "actual"), [("worker", "cleanup"), ("cleanup", "worker"),
                                                ("worker", "receiver"), ("cleanup", "receiver")])
def test_any_other_role_is_refused_before_the_work_starts(wanted: str, actual: str) -> None:
    started = []
    with as_role(actual), pytest.raises(WrongRole), role_cursor(wanted, timeout_ms=TIMEOUT_MS):
        started.append(True)
    assert started == []


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["worker", "cleanup"])
def test_the_migration_role_is_refused(role: str) -> None:
    """It is the login a deployment would most easily mix up with a worker's."""
    with pytest.raises(WrongRole), role_cursor(role, timeout_ms=TIMEOUT_MS):
        pytest.fail("the work started")


@pytest.mark.django_db
def test_each_caller_sets_its_own_timeout() -> None:
    assert TIMEOUT_MS != settings.RECEIVER_STATEMENT_TIMEOUT_MS
    with as_role("worker"):
        for timeout_ms in (TIMEOUT_MS, TIMEOUT_MS * 2):
            with role_cursor("worker", timeout_ms=timeout_ms) as cursor:
                assert current_timeout_ms(cursor) == timeout_ms


@pytest.mark.django_db
def test_the_receiver_uses_its_own_timeout_setting(settings) -> None:
    settings.RECEIVER_STATEMENT_TIMEOUT_MS = TIMEOUT_MS
    with as_role("receiver"), store._cursor() as cursor:
        assert current_timeout_ms(cursor) == TIMEOUT_MS


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_the_timeout_lasts_for_the_helpers_own_transaction() -> None:
    """No outer transaction here, as in production. Without the helper's own, the timeout would end at once."""
    with connection.cursor() as cursor:
        before = current_timeout_ms(cursor)
        cursor.execute(f"SET ROLE {connection.ops.quote_name(ROLES['worker'])}")
        try:
            with role_cursor("worker", timeout_ms=TIMEOUT_MS) as inside:
                assert current_timeout_ms(inside) == TIMEOUT_MS
            assert current_timeout_ms(cursor) == before != TIMEOUT_MS
        finally:
            cursor.execute("RESET ROLE")


@pytest.mark.django_db
def test_a_statement_over_the_timeout_is_cancelled() -> None:
    """The sleep is under the receiver's 3 seconds, so only the timeout given here can end it."""
    with as_role("cleanup"), pytest.raises(OperationalError) as caught, \
            role_cursor("cleanup", timeout_ms=50) as cursor:
        cursor.execute("SELECT pg_sleep(1)")
    assert describe(caught.value) == "QueryCanceled sqlstate=57014 constraint=-"


@pytest.mark.django_db
def test_a_description_leaves_out_the_databases_own_text() -> None:
    with pytest.raises(IntegrityError) as caught, connection.cursor() as cursor:
        cursor.execute("INSERT INTO apps (name, display_name, active, created_at) VALUES (%s, '', NULL, now())",
                       [PLANTED])
    assert PLANTED in str(caught.value)  # so there was something to leave out
    assert describe(caught.value) == "NotNullViolation sqlstate=23502 constraint=-"


def test_a_description_without_a_driver_error_is_the_class_alone() -> None:
    assert describe(DatabaseError(PLANTED)) == "DatabaseError sqlstate=- constraint=-"
