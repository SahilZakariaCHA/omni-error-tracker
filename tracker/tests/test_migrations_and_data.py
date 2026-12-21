"""Phase 6: migrations run forward and back, models match migrations, and test data is fake."""

import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest
from django.conf import settings

TRACKER = Path(__file__).resolve().parents[1]
REPO = TRACKER.parent
APPS_IN_UNDO_ORDER = ["access", "audit", "alerts", "errors"]
# apps counters, app_keys revoked, audit_log (3) and audit_exports (2).
TRIGGERS = 7


def manage(*args: str, database: str | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.test"}
    if database:
        env["TRACKER_DB_NAME"] = database
    return subprocess.run([sys.executable, "manage.py", *args], check=False, cwd=TRACKER, env=env,
                          capture_output=True, text=True, timeout=120)


def owner_connection(dbname: str = "postgres") -> psycopg.Connection:
    db = settings.DATABASES["default"]
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=dbname, user=db["USER"],
                           password=db["PASSWORD"], sslmode=db["OPTIONS"]["sslmode"], autocommit=True)


def admin_connection(dbname: str = "postgres") -> psycopg.Connection:
    db = settings.DATABASES["default"]
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=dbname, user=os.environ["TRACKER_ADMIN_USER"],
                           password=os.environ["TRACKER_ADMIN_PASSWORD"], sslmode=db["OPTIONS"]["sslmode"],
                           autocommit=True)


@pytest.fixture
def scratch_database():
    name = f"tracker_migrations_{uuid.uuid4().hex[:8]}"
    with owner_connection() as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        with admin_connection() as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def snapshot(database: str) -> tuple[set[str], int, int]:
    """Tables, triggers and table grants in the scratch database."""
    with admin_connection(database) as conn:  # the admin sees every table, whoever owns it
        tables = {row[0] for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
        triggers = conn.execute("SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal").fetchone()[0]
        grants = conn.execute("""SELECT count(*) FROM pg_class c, aclexplode(c.relacl) a
                                 WHERE c.relnamespace = 'public'::regnamespace
                                   AND a.grantee <> c.relowner""").fetchone()[0]
    return tables, triggers, grants


def migrate_ok(*args: str, database: str) -> None:
    run = manage("migrate", "--no-input", *args, database=database)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]


def test_migrations_go_to_zero_and_back_twice(scratch_database: str) -> None:
    migrate_ok(database=scratch_database)
    built = snapshot(scratch_database)
    assert len(built[0]) == 10 and built[1] == TRIGGERS and built[2] > 0
    for _ in range(2):
        for app in APPS_IN_UNDO_ORDER:
            migrate_ok(app, "zero", database=scratch_database)
        assert snapshot(scratch_database) == ({"django_migrations"}, 0, 0)
        migrate_ok(database=scratch_database)
        assert snapshot(scratch_database) == built


def test_undoing_the_audit_protection_is_refused_with_rows(scratch_database: str) -> None:
    migrate_ok(database=scratch_database)
    with owner_connection(scratch_database) as conn, conn.transaction():
        conn.execute("SELECT set_config('tracker.actor_subject', 'subject-1', true), "
                     "set_config('tracker.actor_name', 'Sample User', true), "
                     "set_config('tracker.actor_role', 'admin', true)")
        conn.execute("""INSERT INTO audit_log (action, object_type, object_id, outcome, request_id)
                        VALUES ('app.create', 'app', '1', 'allowed', 'r')""")
    migrate_ok("access", "zero", database=scratch_database)
    run = manage("migrate", "--no-input", "audit", "0001", database=scratch_database)
    assert "Unapplying audit.0003" in run.stdout
    assert run.returncode != 0
    assert "audit_log holds rows" in run.stderr
    assert snapshot(scratch_database)[1] == TRIGGERS


def test_secure_database_command(scratch_database: str) -> None:
    """Refuses while the migration role owns the database; then hands the audit tables over."""
    migrate_ok(database=scratch_database)
    refused = manage("secure_database", database=scratch_database)
    assert refused.returncode != 0
    assert "owned by the migration role" in refused.stderr
    with admin_connection() as admin:
        admin.execute(f'ALTER DATABASE "{scratch_database}" OWNER TO {os.environ["TRACKER_ADMIN_USER"]}')
    for _ in range(2):  # idempotent
        run = manage("secure_database", database=scratch_database)
        assert run.returncode == 0, run.stdout + run.stderr
        assert "Database secured." in run.stdout
    with admin_connection(scratch_database) as admin:
        owners = dict(admin.execute("SELECT relname, pg_get_userbyid(relowner) FROM pg_class "
                                    "WHERE relname IN ('audit_log', 'audit_exports')").fetchall())
    assert set(owners.values()) == {settings.TRACKER_AUDIT_OWNER_ROLE}
    undo = manage("migrate", "--no-input", "audit", "zero", database=scratch_database)
    assert undo.returncode != 0
    assert snapshot(scratch_database)[1] == TRIGGERS


def test_a_leftover_test_database_is_handed_back(scratch_database: str) -> None:
    """What the harness does at start-up after a killed run left the database with the admin."""
    from .db_admin import hand_back_leftover_database

    owner = settings.TRACKER_DB_ROLES["owner"]
    with admin_connection() as admin:
        admin.execute(f'ALTER DATABASE "{scratch_database}" OWNER TO {os.environ["TRACKER_ADMIN_USER"]}')
        assert hand_back_leftover_database(admin, scratch_database, owner) is True
        assert hand_back_leftover_database(admin, scratch_database, owner) is False
        assert hand_back_leftover_database(admin, "tracker_no_such_database", owner) is False
    with owner_connection() as conn:
        conn.execute(f'DROP DATABASE "{scratch_database}"')  # the owner can drop it again


def test_models_match_the_migrations() -> None:
    run = manage("makemigrations", "--check", "--dry-run")
    assert run.returncode == 0, run.stdout + run.stderr


# Fake data only: SSNs start 000, phones are 555-01xx, emails use example domains,
# addresses come from the documentation ranges.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
PHONE = re.compile(r"\b\d{3}[-. ]\d{3}[-. ]\d{4}\b")
IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
FAKE_IP_PREFIXES = ("127.", "192.0.2.", "198.51.100.", "203.0.113.", "0.0.0.0")


def scanned_files() -> list[Path]:
    roots = [TRACKER, REPO / "docker"]
    return [path for root in roots for path in root.rglob("*")
            if path.is_file() and path.suffix in {".py", ".sql", ".ini", ".toml", ".yaml", ".json"}
            and "__pycache__" not in path.parts]


def test_test_data_is_fake() -> None:
    problems = []
    for path in scanned_files():
        text = path.read_text()
        problems += [f"{path.name}: {m.group()}" for m in EMAIL.finditer(text)
                     if not m.group().endswith(("@example.com", "@example.org", "@example.net"))]
        problems += [f"{path.name}: {m.group()}" for m in SSN.finditer(text) if not m.group().startswith("000")]
        problems += [f"{path.name}: {m.group()}" for m in PHONE.finditer(text) if m.group()[4:10] != "555-01"]
        problems += [f"{path.name}: {m.group()}" for m in IPV4.finditer(text)
                     if not m.group().startswith(FAKE_IP_PREFIXES)]
    assert problems == []
