"""secure_database refuses whenever the protection it sets up would be hollow.

Each bad setup is made inside an admin transaction that is rolled back, so the shared
roles and the test database are never really changed.
"""

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connection

from access.secure import SecureDatabaseError, premise_problems, secure_database

from .helpers import admin_connection

pytestmark = pytest.mark.django_db
OWNER = settings.TRACKER_DB_ROLES["owner"]
APP_ROLES = [name for role, name in settings.TRACKER_DB_ROLES.items() if role != "owner"]
AUDIT_OWNER = settings.TRACKER_AUDIT_OWNER_ROLE


def problems_after(setup: str | None = None, **overrides) -> list[str]:
    """The premise problems once `setup` has run as the admin, all rolled back afterwards."""
    args = {"owner": OWNER, "roles": APP_ROLES, "audit_owner": AUDIT_OWNER, **overrides}
    admin = admin_connection()
    try:
        if setup:
            admin.execute(setup.format(db=connection.settings_dict["NAME"]))
        return premise_problems(admin, **args)
    finally:
        admin.rollback()
        admin.close()


def test_the_secured_test_database_meets_every_premise() -> None:
    assert problems_after() == []


@pytest.mark.parametrize(
    "setup, expected",
    [
        ('ALTER DATABASE "{db}" OWNER TO tracker_owner', "owned by the migration role"),
        ("ALTER SCHEMA public OWNER TO tracker_owner", "Schema public is owned by tracker_owner"),
        ("GRANT tracker_audit_owner TO tracker_owner", "tracker_owner is a member of the audit owner"),
        ("GRANT tracker_audit_owner TO tracker_screens WITH INHERIT FALSE, SET TRUE",
         "tracker_screens is a member of the audit owner"),
        ("ALTER ROLE tracker_owner CREATEROLE", "superuser or can create roles"),
        ("ALTER ROLE tracker_owner SUPERUSER", "superuser or can create roles"),
        ("ALTER ROLE tracker_audit_owner LOGIN", "must be NOLOGIN"),
    ],
)
def test_each_unsafe_setup_is_refused(setup: str, expected: str) -> None:
    assert any(expected in problem for problem in problems_after(setup))


@pytest.mark.parametrize("audit_owner", [OWNER, "tracker_readonly"])
def test_the_audit_owner_must_be_its_own_role(audit_owner: str) -> None:
    problems = problems_after(audit_owner=audit_owner)
    assert any("must be its own role" in problem for problem in problems)


def test_a_login_audit_owner_is_refused() -> None:
    assert any("must be NOLOGIN" in problem for problem in problems_after(audit_owner="tracker_readonly"))


def test_missing_roles_are_refused() -> None:
    problems = problems_after(audit_owner="tracker_nobody", owner="tracker_nobody_else")
    assert any("tracker_nobody doesn't exist" in problem for problem in problems)
    assert any("tracker_nobody_else doesn't exist" in problem for problem in problems)


def test_secure_database_lists_every_problem_and_changes_nothing() -> None:
    admin = admin_connection()
    try:
        admin.execute("GRANT tracker_audit_owner TO tracker_owner")
        admin.execute("ALTER ROLE tracker_owner CREATEROLE")
        with pytest.raises(SecureDatabaseError) as error:
            secure_database(admin, owner=OWNER, roles=APP_ROLES, audit_owner=AUDIT_OWNER)
        assert "member of the audit owner" in str(error.value)
        assert "can create roles" in str(error.value)
    finally:
        admin.rollback()
        admin.close()


def test_the_command_secures_the_database_in_process(capsys) -> None:
    call_command("secure_database")
    assert "Database secured." in capsys.readouterr().out


def test_the_command_reports_a_failed_admin_login(monkeypatch) -> None:
    monkeypatch.setenv("TRACKER_ADMIN_PASSWORD", "local-only-wrong-password")
    with pytest.raises(CommandError, match="secure_database failed: OperationalError"):
        call_command("secure_database")
