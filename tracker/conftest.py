"""Test harness for the tracker.

- Stops the run at once if the local Postgres or Redis isn't there, instead of skipping tests,
  so "tests pass" always means the database was really tested.
- Lays the test database out as production will be: owned by the admin, then secured by
  `secure_database` (audit tables owned by their NOLOGIN role, no PUBLIC access).
- Hands a test database left over by a killed run back to the migration role first,
  so the next run can drop it.
"""

import os
from collections.abc import Callable
from importlib import import_module

import psycopg
import pytest
from psycopg import sql


def connect(dbname: str, *, admin: bool = False) -> psycopg.Connection:
    from django.conf import settings

    db = settings.DATABASES["default"]
    user = os.environ["TRACKER_ADMIN_USER"] if admin else db["USER"]
    password = os.environ["TRACKER_ADMIN_PASSWORD"] if admin else db["PASSWORD"]
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=dbname, user=user, password=password,
                           sslmode=db["OPTIONS"]["sslmode"], connect_timeout=3, autocommit=True)


def pytest_sessionstart(session: pytest.Session) -> None:
    from django.conf import settings

    db = settings.DATABASES["default"]
    try:
        connect("postgres").close()
    except psycopg.Error:
        pytest.exit(
            f"Postgres isn't reachable at {db['HOST']}:{db['PORT']} as {db['USER']}. "
            "Start it with: docker compose up -d postgres",
            returncode=3,
        )
    from tests.redis_check import check_redis

    check_redis(settings.RECEIVER_REDIS_URL)
    check_redis(settings.JOBS_BROKER_URL, variable="JOBS_BROKER_URL", database="14")
    from tests.db_admin import hand_back_leftover_database

    test_name = db.get("TEST", {}).get("NAME") or f"test_{db['NAME']}"
    with connect("postgres", admin=True) as admin:
        hand_back_leftover_database(admin, test_name, settings.TRACKER_DB_ROLES["owner"])


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    from django.conf import settings
    from django.db import connection

    from access.secure import secure_database

    name = connection.settings_dict["NAME"]
    roles = settings.TRACKER_DB_ROLES
    with connect("postgres", admin=True) as admin:
        admin.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(
            sql.Identifier(name), sql.Identifier(os.environ["TRACKER_ADMIN_USER"])))
    with connect(name, admin=True) as admin:
        secure_database(admin, owner=roles["owner"],
                        roles=[role_name for role, role_name in roles.items() if role != "owner"],
                        audit_owner=settings.TRACKER_AUDIT_OWNER_ROLE)
    yield
    # Hand the database back so Django can drop it as the migration role.
    with connect("postgres", admin=True) as admin:
        admin.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(
            sql.Identifier(name), sql.Identifier(roles["owner"])))


@pytest.fixture
def default_rules() -> Callable[[], None]:
    """The three default alert rules, put back with their migration's own SQL, and nothing else beside them.

    A test that really commits ends with alert_rules emptied, and Django doesn't restore a migration's rows.
    Every test that needs rules uses this, or a "no alert" test could pass because there are none.
    """
    from django.db import connection

    from alerts.models import AlertRule

    migration = import_module("alerts.migrations.0004_default_rules")

    def put_back() -> None:
        with connection.cursor() as cursor:
            cursor.execute(migration.DEFAULT_RULES)
        found = sorted(AlertRule.objects.values_list("kind", "app", "environment", "enabled"))
        assert found == [(kind, None, "production", True) for kind in ("new_issue", "regression", "spike")]

    put_back()
    return put_back
