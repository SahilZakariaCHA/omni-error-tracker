"""Phase 5: the audit log, its protection, and what each database role may do."""

import importlib
from contextlib import contextmanager

import pytest
from django.conf import settings
from django.db import ProgrammingError, connection, transaction

from audit.models import AuditExport, AuditLog
from errors.models import App

from .helpers import an_app, an_event, an_issue

pytestmark = pytest.mark.django_db
ROLES = settings.TRACKER_DB_ROLES
COUNTERS = "app_mismatch_count, invalid_report_count, scrubbed_count"
ALL_TABLES = {"apps", "app_keys", "issues", "events", "issue_hourly_counts",
              "alert_rules", "alert_log", "audit_log", "audit_exports"}

# The privilege map from docs/plans/step-3.md, section 4. "UPDATE(a, b)" is column-level.
EXPECTED = {
    "receiver": {
        "apps": {"SELECT", f"UPDATE({COUNTERS})"},
        "app_keys": {"SELECT"},
        "issues": {"SELECT", "INSERT", "UPDATE"},
        "events": {"INSERT", "SELECT(app_id, environment, event_id, id)"},
    },
    "screens": {
        "apps": {"SELECT", "INSERT", "UPDATE(active, display_name)"},
        "app_keys": {"SELECT", "INSERT", "UPDATE(revoked_at, revoked_by)"},
        "issues": {"SELECT", "UPDATE(resolved_at, resolved_by, status)"},
        "events": {"SELECT"},
        "issue_hourly_counts": {"SELECT"},
        "alert_rules": {"SELECT", "INSERT", "UPDATE"},
        "alert_log": {"SELECT"},
        "audit_log": {"SELECT", "INSERT"},
        "audit_exports": {"SELECT"},
    },
    "worker": {
        "apps": {"SELECT"},
        "issues": {"SELECT"},
        "events": {"SELECT"},
        "issue_hourly_counts": {"SELECT", "INSERT", "UPDATE"},
        "alert_rules": {"SELECT"},
        "alert_log": {"SELECT", "INSERT", "UPDATE"},
        "audit_log": {"SELECT"},
        "audit_exports": {"SELECT", "INSERT"},
    },
    "cleanup": {
        "events": {"SELECT", "DELETE"},
        "issues": {"SELECT", "DELETE"},
        "issue_hourly_counts": {"SELECT", "DELETE"},
        "alert_log": {"SELECT", "DELETE", "UPDATE(issue_id)"},
    },
    "readonly": {table: {"SELECT"} for table in ALL_TABLES},
}

GRANTS_SQL = """
    SELECT c.relname, a.privilege_type, NULL
      FROM pg_class c, aclexplode(c.relacl) a
     WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' AND a.grantee = %(role)s::regrole
    UNION ALL
    SELECT c.relname, a.privilege_type, att.attname
      FROM pg_class c JOIN pg_attribute att ON att.attrelid = c.oid, aclexplode(att.attacl) a
     WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' AND a.grantee = %(role)s::regrole
"""


def actual_grants(role: str) -> dict[str, set[str]]:
    with connection.cursor() as cursor:
        cursor.execute(GRANTS_SQL, {"role": ROLES[role]})
        rows = cursor.fetchall()
    tables: dict[str, set[str]] = {}
    columns: dict[tuple[str, str], list[str]] = {}
    for table, privilege, column in rows:
        if column is None:
            tables.setdefault(table, set()).add(privilege)
        else:
            columns.setdefault((table, privilege), []).append(column)
    for (table, privilege), names in columns.items():
        tables.setdefault(table, set()).add(f"{privilege}({', '.join(sorted(names))})")
    return tables


@pytest.mark.parametrize("role", sorted(EXPECTED))
def test_each_role_has_exactly_the_mapped_privileges(role: str) -> None:
    assert actual_grants(role) == EXPECTED[role]


def test_the_owner_role_holds_no_extra_grants_and_public_has_none() -> None:
    with connection.cursor() as cursor:
        cursor.execute("""SELECT count(*) FROM pg_class c, aclexplode(c.relacl) a
                          WHERE c.relnamespace = 'public'::regnamespace AND a.grantee = 0""")
        assert cursor.fetchone()[0] == 0


def test_every_table_is_in_the_map() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        tables = {row[0] for row in cursor.fetchall()} - {"django_migrations"}
    assert tables == ALL_TABLES
    assert set().union(*EXPECTED.values()) == ALL_TABLES


@contextmanager
def as_role(role: str):
    """Runs statements as another role inside a savepoint of the test's transaction."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL ROLE {connection.ops.quote_name(ROLES[role])}")
        yield cursor
        cursor.execute("RESET ROLE")


def refusal(role: str, sql: str, params: list | None = None) -> str:
    """The error text when `role` runs `sql`, or "" if it was allowed."""
    try:
        with as_role(role) as cursor:
            cursor.execute(sql, params)
    except ProgrammingError as error:
        return str(error)
    return ""


def an_audit_row(**fields) -> AuditLog:
    values = {"actor_subject": "subject-1", "actor_name": "Sample User", "actor_role": "viewer",
              "action": "issue.view", "object_type": "issue", "object_id": "1", "outcome": "allowed",
              "request_id": "req-1", **fields}
    return AuditLog.objects.create(**values)


def an_export(**fields) -> AuditExport:
    values = {"first_audit_id": 1, "last_audit_id": 10, "s3_object": "audit/sample-0001.jsonl",
              "row_count": 10, "checksum": "c" * 64, **fields}
    return AuditExport.objects.create(**values)


CHANGES = ["UPDATE {table} SET id = id", "DELETE FROM {table}", "TRUNCATE {table}"]


@pytest.mark.parametrize("role", ["receiver", "screens", "worker", "cleanup", "readonly"])
@pytest.mark.parametrize("table", ["audit_log", "audit_exports"])
@pytest.mark.parametrize("change", CHANGES)
def test_no_role_can_change_the_audit_tables(role: str, table: str, change: str) -> None:
    an_audit_row()
    an_export()
    assert "permission denied" in refusal(role, change.format(table=table))


@pytest.mark.parametrize("table", ["audit_log", "audit_exports"])
@pytest.mark.parametrize("change", CHANGES)
def test_even_the_owner_cannot_change_the_audit_tables(table: str, change: str) -> None:
    an_audit_row()
    an_export()
    with pytest.raises(ProgrammingError, match="append-only"), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(change.format(table=table))


@pytest.mark.parametrize("table", ["audit_log", "audit_exports"])
def test_cleanup_cannot_even_read_the_audit_tables(table: str) -> None:
    assert "permission denied" in refusal("cleanup", f"SELECT 1 FROM {table}")


def test_screens_write_the_audit_log_and_the_worker_does_not() -> None:
    sql = """INSERT INTO audit_log (actor_subject, actor_name, actor_role, action, object_type,
                                    object_id, outcome, request_id)
             VALUES ('subject-1', 'Sample User', 'admin', 'key.revoke', 'app_key', '1', 'allowed', 'req-2')"""
    assert refusal("screens", sql) == ""
    assert "permission denied" in refusal("worker", sql)


@pytest.mark.parametrize("role", sorted(EXPECTED))
@pytest.mark.parametrize("table", ["apps", "app_keys"])
def test_no_role_can_delete_apps_or_keys(role: str, table: str) -> None:
    assert "permission denied" in refusal(role, f"DELETE FROM {table}")


def test_the_receiver_can_run_the_step_4_write() -> None:
    app = an_app()
    statements = [
        ("""INSERT INTO issues (app_id, environment, fingerprint, error_type, first_seen, last_seen)
            VALUES (%s, 'production', %s, 'ValueError', now(), now())
            ON CONFLICT (app_id, environment, fingerprint) DO NOTHING""", [app.pk, "v1:" + "cd" * 32]),
        ("SELECT id FROM issues WHERE app_id = %s FOR UPDATE", [app.pk]),
        ("""INSERT INTO events (issue_id, app_id, environment, event_id, frames, timestamp)
            SELECT id, app_id, environment, '00000000-0000-4000-8000-000000000001', '[]', now()
              FROM issues WHERE app_id = %s
            ON CONFLICT (app_id, environment, event_id) WHERE event_id IS NOT NULL DO NOTHING
            RETURNING id""", [app.pk]),
        ("UPDATE issues SET event_count = event_count + 1, last_seen = now() WHERE app_id = %s", [app.pk]),
        ("SELECT id FROM apps WHERE id = %s FOR UPDATE", [app.pk]),
        ("UPDATE apps SET scrubbed_count = scrubbed_count + 1 WHERE id = %s", [app.pk]),
    ]
    with as_role("receiver") as cursor:
        for sql, params in statements:
            cursor.execute(sql, params)
    app.refresh_from_db()
    assert app.scrubbed_count == 1


def test_the_receiver_can_only_update_the_counters() -> None:
    app = an_app()
    assert "permission denied" in refusal("receiver", "UPDATE apps SET name = 'other-app' WHERE id = %s", [app.pk])
    assert "permission denied" in refusal("receiver", "UPDATE apps SET active = false WHERE id = %s", [app.pk])
    assert "permission denied" in refusal("receiver", "DELETE FROM events")
    assert "permission denied" in refusal("receiver", "SELECT frames, route, task FROM events")


def test_cleanup_deletes_events_then_issues() -> None:
    issue = an_issue(an_app())
    an_event(issue)
    with as_role("cleanup") as cursor:
        cursor.execute("DELETE FROM events WHERE issue_id = %s", [issue.pk])
        cursor.execute("DELETE FROM issues WHERE id = %s", [issue.pk])
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert not App.objects.get(pk=issue.app_id).issues.exists()


def test_the_audit_tables_have_no_foreign_keys() -> None:
    with connection.cursor() as cursor:
        cursor.execute("""SELECT conname FROM pg_constraint WHERE contype = 'f'
                          AND conrelid IN ('audit_log'::regclass, 'audit_exports'::regclass)""")
        assert cursor.fetchall() == []


def test_audit_defaults_and_empty_client_ip() -> None:
    row = AuditLog.objects.get(pk=an_audit_row(client_ip=None).pk)
    assert row.client_ip is None
    assert row.occurred_at is not None
    an_audit_row(client_ip="192.0.2.10")


@pytest.mark.parametrize(
    "build, fields",
    [(an_audit_row, {"outcome": "maybe"}), (an_export, {"last_audit_id": 0}),
     (an_export, {"row_count": 0}), (an_export, {"checksum": "not-hex"})],
)
def test_bad_audit_values_are_refused(build, fields: dict) -> None:
    from .helpers import refused

    assert refused(lambda: build(**fields))


def test_each_export_starts_at_a_new_audit_id() -> None:
    from .helpers import refused

    an_export()
    assert refused(lambda: an_export(last_audit_id=20))


PROTECTION = importlib.import_module("audit.migrations.0002_append_only")
GRANTS = importlib.import_module("access.migrations.0001_grants")


class FakeEditor:
    def __init__(self) -> None:
        self.connection = connection


def test_undoing_the_protection_is_refused_while_audit_rows_exist() -> None:
    an_audit_row()
    with pytest.raises(RuntimeError, match="audit_log holds rows"):
        PROTECTION.refuse_if_audit_rows(None, FakeEditor())


def test_undoing_the_protection_is_allowed_when_empty() -> None:
    PROTECTION.refuse_if_audit_rows(None, FakeEditor())


def test_grants_fail_clearly_when_a_role_is_missing() -> None:
    with connection.cursor() as cursor, pytest.raises(RuntimeError, match="tracker_nobody"):
        GRANTS.check_roles_exist(cursor, ["tracker_receiver", "tracker_nobody"])
