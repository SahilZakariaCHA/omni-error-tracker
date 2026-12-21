"""Test harness for the tracker.

- Stops the run at once if the local Postgres or Redis isn't there, instead of skipping tests,
  so "tests pass" always means the database was really tested.
- Lays the test database out as production will be: owned by the admin, then secured by
  `secure_database` (audit tables owned by their NOLOGIN role, no PUBLIC access).
- Hands a test database left over by a killed run back to the migration role first,
  so the next run can drop it.
"""

import os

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
    check_redis(settings.RECEIVER_REDIS_URL)
    from tests.db_admin import hand_back_leftover_database

    test_name = db.get("TEST", {}).get("NAME") or f"test_{db['NAME']}"
    with connect("postgres", admin=True) as admin:
        hand_back_leftover_database(admin, test_name, settings.TRACKER_DB_ROLES["owner"])


def check_redis(url: str | None) -> None:
    """Stops the run, never skips, if the receiver's Redis isn't there."""
    import redis

    try:
        redis.Redis.from_url(url or "", socket_connect_timeout=2, socket_timeout=2).ping()
    except (redis.RedisError, ValueError):
        pytest.exit("Redis isn't reachable at RECEIVER_REDIS_URL. Start it with: docker compose up -d redis",
                    returncode=3)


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
