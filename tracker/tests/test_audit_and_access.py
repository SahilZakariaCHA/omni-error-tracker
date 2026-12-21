"""The audit log, its protection, and exactly what each database role may do."""

import importlib

import psycopg
import pytest
from django.conf import settings
from django.db import ProgrammingError, connection, transaction

from audit.actor import set_actor
from errors.models import App, Issue, IssueHourlyCount

from .helpers import (
    AUDIT_INSERT,
    COMMITTING_APPS,
    admin_connection,
    an_app,
    an_audit_row,
    an_event,
    an_export,
    an_issue,
    as_actor,
    as_role,
    refusal,
    refused,
)

pytestmark = pytest.mark.django_db
ROLES = settings.TRACKER_DB_ROLES
AUDIT_OWNER = settings.TRACKER_AUDIT_OWNER_ROLE
DENIED = "permission denied for table"
ALL_TABLES = {"apps", "app_keys", "issues", "events", "issue_hourly_counts",
              "alert_rules", "alert_log", "audit_log", "audit_exports"}
AUDIT_TRIGGERS = {"audit_log_no_change", "audit_log_no_truncate", "audit_log_actor_from_session",
                  "audit_exports_no_change", "audit_exports_no_truncate"}


def cols(privilege: str, columns: str) -> str:
    """A column-level grant, written the way actual_grants reports it."""
    return f"{privilege}({', '.join(sorted(c.strip() for c in columns.split(',')))})"


KEYS_WITHOUT_HASH = ("id, app_id, environment, key_prefix, hash_scheme, created_at, created_by, "
                     "revoked_at, revoked_by")
COUNTERS = "scrubbed_count, invalid_report_count, app_mismatch_count"

# The privilege map from docs/plans/step-3.md, section 4: only the columns each role needs.
EXPECTED = {
    "receiver": {
        "apps": {cols("SELECT", f"id, name, active, {COUNTERS}"), cols("UPDATE", COUNTERS)},
        "app_keys": {cols("SELECT", "id, app_id, environment, key_hash, revoked_at")},
        "issues": {
            cols("SELECT", "id, app_id, environment, fingerprint, status, event_count, last_seen"),
            cols("INSERT", "app_id, environment, fingerprint, error_type, first_seen, last_seen"),
            cols("UPDATE", "event_count, last_seen, status, resolved_at, resolved_by, regressed_at"),
        },
        "events": {
            cols("SELECT", "id, app_id, environment, event_id"),
            cols("INSERT", "issue_id, app_id, environment, event_id, task, route, frames, timestamp, scrubbed"),
        },
    },
    "screens": {
        "apps": {"SELECT", cols("INSERT", "name, display_name, active"), cols("UPDATE", "display_name, active")},
        "app_keys": {
            cols("SELECT", KEYS_WITHOUT_HASH),
            cols("INSERT", "app_id, environment, key_hash, key_prefix, hash_scheme, created_by"),
            cols("UPDATE", "revoked_at, revoked_by"),
        },
        "issues": {"SELECT", cols("UPDATE", "status, resolved_at, resolved_by")},
        "events": {"SELECT"},
        "issue_hourly_counts": {"SELECT"},
        "alert_rules": {
            "SELECT",
            cols("INSERT", "kind, app_id, environment, enabled, spike_multiplier, spike_min_count, "
                           "cooldown_hours, updated_by"),
            cols("UPDATE", "enabled, spike_multiplier, spike_min_count, cooldown_hours, updated_at, updated_by"),
        },
        "alert_log": {"SELECT"},
        "audit_log": {"SELECT", cols("INSERT", "action, object_type, object_id, outcome, request_id, client_ip")},
        "audit_exports": {"SELECT"},
    },
    "worker": {
        "apps": {cols("SELECT", "id, name, display_name, active")},
        "issues": {cols("SELECT", "id, app_id, environment, error_type, status, first_seen, last_seen, "
                                  "regressed_at")},
        "events": {cols("SELECT", "id, issue_id, received_at")},
        "issue_hourly_counts": {"SELECT", cols("INSERT", "issue_id, hour, count"), cols("UPDATE", "count")},
        "alert_rules": {"SELECT"},
        "alert_log": {"SELECT", cols("INSERT", "issue_id, rule_id, kind, window_start, status"),
                      cols("UPDATE", "status, attempts, sent_at")},
        "audit_log": {"SELECT"},
        "audit_exports": {"SELECT", cols("INSERT", "first_audit_id, last_audit_id, s3_object, row_count, "
                                                   "checksum, previous_checksum")},
    },
    "cleanup": {
        "events": {cols("SELECT", "id, issue_id, received_at"), "DELETE"},
        "issues": {cols("SELECT", "id, last_seen"), "DELETE"},
        "issue_hourly_counts": {cols("SELECT", "id, hour"), "DELETE"},
        "alert_log": {cols("SELECT", "id, created_at"), "DELETE"},
    },
    "readonly": {
        **{table: {"SELECT"} for table in ALL_TABLES - {"app_keys"}},
        "app_keys": {cols("SELECT", KEYS_WITHOUT_HASH)},
    },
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


def actual_grants(role_name: str) -> dict[str, set[str]]:
    with connection.cursor() as cursor:
        cursor.execute(GRANTS_SQL, {"role": role_name})
        rows = cursor.fetchall()
    tables: dict[str, set[str]] = {}
    columns: dict[tuple[str, str], list[str]] = {}
    for table, privilege, column in rows:
        if column is None:
            tables.setdefault(table, set()).add(privilege)
        else:
            columns.setdefault((table, privilege), []).append(column)
    for (table, privilege), names in columns.items():
        tables.setdefault(table, set()).add(cols(privilege, ", ".join(names)))
    return tables


@pytest.mark.parametrize("role", sorted(EXPECTED))
def test_each_role_has_exactly_the_mapped_privileges(role: str) -> None:
    assert actual_grants(ROLES[role]) == EXPECTED[role]


def test_public_has_no_table_grants() -> None:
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


def test_only_the_trackers_roles_may_connect_and_nobody_makes_temp_tables() -> None:
    with connection.cursor() as cursor:
        cursor.execute("""SELECT coalesce(pg_get_userbyid(nullif(a.grantee, 0)), 'PUBLIC'), a.privilege_type
                            FROM pg_database d, aclexplode(d.datacl) a
                           WHERE d.datname = current_database() AND a.grantee <> d.datdba""")
        grants = set(cursor.fetchall())
    assert grants == {(name, "CONNECT") for name in ROLES.values()}


# What the step 4 receiver and the step 6 jobs will run, as their own roles.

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
        ("""UPDATE issues SET event_count = event_count + 1, last_seen = now(),
                   status = 'unresolved', resolved_at = NULL, resolved_by = NULL, regressed_at = now()
             WHERE app_id = %s AND status = 'resolved'""", [app.pk]),
        ("UPDATE issues SET event_count = event_count + 1, last_seen = now() WHERE app_id = %s", [app.pk]),
        ("SELECT id FROM apps WHERE id = %s FOR UPDATE", [app.pk]),
        ("UPDATE apps SET scrubbed_count = scrubbed_count + 1 WHERE id = %s", [app.pk]),
    ]
    with as_role("receiver") as cursor:
        for statement, params in statements:
            cursor.execute(statement, params)
    app.refresh_from_db()
    assert app.scrubbed_count == 1


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE apps SET name = 'other-app'",
        "UPDATE apps SET active = false",
        "UPDATE issues SET fingerprint = 'v1:' || repeat('0', 64)",
        "UPDATE issues SET error_type = 'Other', app_id = app_id",
        "UPDATE issues SET first_seen = now()",
        "DELETE FROM events",
        "SELECT frames, route, task FROM events",
        "SELECT received_at FROM events",
        ("INSERT INTO events (issue_id, app_id, environment, frames, timestamp, received_at) "
        "VALUES (1, 1, 'production', '[]', now(), now())"),
        "SELECT created_by FROM app_keys",
        "SELECT display_name FROM apps",
    ],
)
def test_the_receiver_is_refused_everything_else(statement: str) -> None:
    an_issue(an_app())
    assert DENIED in refusal("receiver", statement)


def test_the_worker_can_roll_up_counts_and_log_alerts() -> None:
    issue = an_issue(an_app())
    an_event(issue)
    with as_role("worker") as cursor:
        for _ in range(2):
            cursor.execute("""INSERT INTO issue_hourly_counts (issue_id, hour, count)
                              SELECT issue_id, date_trunc('hour', received_at AT TIME ZONE 'UTC') AT TIME ZONE 'UTC',
                                     count(*) FROM events GROUP BY 1, 2
                              ON CONFLICT (issue_id, hour) DO UPDATE SET count = EXCLUDED.count""")
        cursor.execute("""INSERT INTO alert_log (issue_id, kind, window_start, status)
                          VALUES (%s, 'new_issue', '2026-12-21T10:00:00Z', 'pending') RETURNING id""", [issue.pk])
        alert_id = cursor.fetchone()[0]
        cursor.execute("UPDATE alert_log SET status = 'sent', attempts = attempts + 1, sent_at = now() "
                       "WHERE id = %s", [alert_id])
    assert IssueHourlyCount.objects.get(issue=issue).count == 1


@pytest.mark.parametrize("statement", ["SELECT frames FROM events", "SELECT route FROM events",
                                       "UPDATE alert_log SET kind = 'spike'", "UPDATE issues SET status = 'ignored'"])
def test_the_worker_is_refused_what_it_doesnt_need(statement: str) -> None:
    assert DENIED in refusal("worker", statement)


def test_cleanup_deletes_an_expired_issue_with_its_counts_and_keeps_its_alerts() -> None:
    issue = an_issue(an_app())
    an_event(issue)
    IssueHourlyCount.objects.create(issue=issue, hour="2026-12-21T10:00:00Z", count=1)
    with as_role("worker") as cursor:
        cursor.execute("""INSERT INTO alert_log (issue_id, kind, window_start, status)
                          VALUES (%s, 'new_issue', '2026-12-21T10:00:00Z', 'sent')""", [issue.pk])
    with as_role("cleanup") as cursor:
        cursor.execute("DELETE FROM events WHERE issue_id = %s", [issue.pk])
        cursor.execute("""DELETE FROM issues i WHERE i.id = %s
                          AND NOT EXISTS (SELECT 1 FROM events e WHERE e.issue_id = i.id)""", [issue.pk])
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert not Issue.objects.filter(pk=issue.pk).exists()
    assert not IssueHourlyCount.objects.exists()
    with connection.cursor() as cursor:
        cursor.execute("SELECT issue_id, status FROM alert_log")
        assert cursor.fetchall() == [(None, "sent")]


@pytest.mark.parametrize("role", sorted(EXPECTED))
@pytest.mark.parametrize("table", ["apps", "app_keys"])
def test_no_role_can_delete_apps_or_keys(role: str, table: str) -> None:
    assert DENIED in refusal(role, f"DELETE FROM {table}")


@pytest.mark.parametrize("role", ["screens", "worker", "cleanup", "readonly"])
def test_only_the_receiver_can_read_key_hashes(role: str) -> None:
    assert DENIED in refusal(role, "SELECT key_hash FROM app_keys")


# The audit log: written only by screens, with the actor from the session.

def test_screens_write_the_audit_log_with_the_actor_from_the_session() -> None:
    row_id = an_audit_row(client_ip="192.0.2.10")
    with as_role("readonly") as cursor:
        cursor.execute("SELECT actor_subject, actor_name, actor_role, occurred_at IS NOT NULL, host(client_ip) "
                       "FROM audit_log WHERE id = %s", [row_id])
        assert cursor.fetchone() == ("subject-1", "Sample User", "admin", True, "192.0.2.10")


def test_the_migration_role_cannot_read_the_audit_log() -> None:
    with pytest.raises(ProgrammingError, match=DENIED), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM audit_log")


def test_an_audit_row_without_a_session_actor_is_refused() -> None:
    error = refusal("screens", AUDIT_INSERT, ["issue.view", "allowed", None])
    assert "audit actor is not set" in error


@pytest.mark.parametrize("column, value", [("actor_subject", "'someone-else'"), ("actor_name", "'x'"),
                                           ("actor_role", "'admin'"), ("occurred_at", "now()")])
def test_screens_cannot_write_the_actor_or_the_time(column: str, value: str) -> None:
    statement = (f"INSERT INTO audit_log (action, object_type, object_id, outcome, request_id, {column}) "
                 f"VALUES ('issue.view', 'issue', '1', 'allowed', 'req-1', {value})")
    with as_role("screens") as cursor:
        as_actor(cursor)
        try:
            with transaction.atomic():
                cursor.execute(statement)
        except ProgrammingError as error:
            assert DENIED in str(error)
        else:
            pytest.fail("screens wrote an audit column it must not")


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_the_actor_is_gone_once_its_transaction_commits() -> None:
    """A pooled connection must never carry one request's actor into the next."""
    with transaction.atomic(), connection.cursor() as cursor:
        set_actor(cursor, subject="subject-9", name="Sample User", role="admin")
        cursor.execute("SELECT current_setting('tracker.actor_subject', true)")
        assert cursor.fetchone()[0] == "subject-9"
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('tracker.actor_subject', true)")
        assert cursor.fetchone()[0] in (None, "")
    assert "audit actor is not set" in refusal("screens", AUDIT_INSERT, ["issue.view", "allowed", None])


def test_worker_cannot_write_the_audit_log() -> None:
    with as_role("worker") as cursor:
        as_actor(cursor)
        try:
            with transaction.atomic():
                cursor.execute(AUDIT_INSERT, ["issue.view", "allowed", None])
        except ProgrammingError as error:
            assert DENIED in str(error)
        else:
            pytest.fail("worker wrote to the audit log")


CHANGES = ["UPDATE {table} SET id = id", "DELETE FROM {table}", "TRUNCATE {table}"]


@pytest.mark.parametrize("role", ["receiver", "screens", "worker", "cleanup", "readonly"])
@pytest.mark.parametrize("table", ["audit_log", "audit_exports"])
@pytest.mark.parametrize("change", CHANGES)
def test_no_role_can_change_the_audit_tables(role: str, table: str, change: str) -> None:
    an_audit_row()
    an_export()
    assert DENIED in refusal(role, change.format(table=table))


@pytest.mark.parametrize("table", ["audit_log", "audit_exports"])
def test_cleanup_cannot_even_read_the_audit_tables(table: str) -> None:
    assert DENIED in refusal("cleanup", f"SELECT 1 FROM {table}")


# The audit tables' owner: a NOLOGIN role the migration role can't become.

def test_the_audit_tables_and_functions_belong_to_the_audit_owner() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT relname, pg_get_userbyid(relowner) FROM pg_class "
                       "WHERE relname IN ('audit_log', 'audit_exports')")
        assert dict(cursor.fetchall()) == {"audit_log": AUDIT_OWNER, "audit_exports": AUDIT_OWNER}
        cursor.execute("SELECT proname, pg_get_userbyid(proowner) FROM pg_proc "
                       "WHERE proname IN ('audit_append_only', 'audit_actor_from_session')")
        assert dict(cursor.fetchall()) == {"audit_append_only": AUDIT_OWNER, "audit_actor_from_session": AUDIT_OWNER}


def test_the_audit_triggers_are_enabled() -> None:
    with connection.cursor() as cursor:
        cursor.execute("""SELECT tgname, tgenabled FROM pg_trigger
                          WHERE tgrelid IN ('audit_log'::regclass, 'audit_exports'::regclass) AND NOT tgisinternal""")
        assert dict(cursor.fetchall()) == {name: "O" for name in AUDIT_TRIGGERS}


@pytest.mark.parametrize(
    "statement, message",
    [
        ("DROP TRIGGER audit_log_no_change ON audit_log", "must be owner"),
        ("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_change", "must be owner"),
        ("ALTER TABLE audit_log DISABLE TRIGGER USER", "must be owner"),
        (("CREATE OR REPLACE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql "
         "AS $$ BEGIN RETURN NULL; END; $$"), "must be owner"),
        ("DROP TABLE audit_log", "must be owner"),
        ("ALTER TABLE audit_log OWNER TO tracker_owner", "must be owner"),
        ("GRANT DELETE ON audit_log TO tracker_cleanup", "permission denied"),
        ("DELETE FROM audit_log", DENIED),
        (f"SET ROLE {AUDIT_OWNER}", "permission denied to set role"),
        ("DROP SCHEMA public CASCADE", "must be owner of schema"),
    ],
)
def test_the_migration_role_cannot_undo_the_audit_protection(statement: str, message: str) -> None:
    with pytest.raises(ProgrammingError, match=message), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(statement)


@pytest.mark.parametrize("table", ["audit_log", "audit_exports"])
@pytest.mark.parametrize("change", CHANGES)
def test_even_the_audit_owner_cannot_change_the_audit_tables(table: str, change: str) -> None:
    """Acting as the NOLOGIN owner needs the admin; the triggers still refuse."""
    admin = admin_connection()
    try:
        admin.execute(f"SET LOCAL ROLE {AUDIT_OWNER}")
        set_actor(admin.cursor(), subject="subject-1", name="Sample User", role="admin")
        admin.execute(AUDIT_INSERT, ["issue.view", "allowed", None])
        admin.execute("INSERT INTO audit_exports (first_audit_id, last_audit_id, s3_object, row_count, checksum) "
                      "VALUES (1, 1, 'audit/sample.jsonl', 1, repeat('c', 64))")
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"), admin.transaction():
            admin.execute(change.format(table=table))
    finally:
        admin.rollback()
        admin.close()


def test_the_audit_tables_have_no_foreign_keys() -> None:
    with connection.cursor() as cursor:
        cursor.execute("""SELECT conname FROM pg_constraint WHERE contype = 'f'
                          AND conrelid IN ('audit_log'::regclass, 'audit_exports'::regclass)""")
        assert cursor.fetchall() == []


def test_bad_audit_values_are_refused() -> None:
    def insert_as(role: str, statement: str) -> None:
        with as_role(role) as cursor:
            as_actor(cursor)
            cursor.execute(statement)

    insert_log = AUDIT_INSERT.replace("%s", "{}")
    assert refused(lambda: insert_as("screens", insert_log.format("'issue.view'", "'maybe'", "NULL")))
    for first, last, rows, checksum in [(1, 0, 1, "c" * 64), (1, 1, 0, "c" * 64), (1, 1, 1, "not-hex")]:
        assert refused(lambda f=first, l=last, r=rows, c=checksum: an_export(first=f, last=l, rows=r, checksum=c))


def test_each_export_starts_at_a_new_audit_id() -> None:
    an_export()
    assert refused(lambda: an_export(last=20))


PROTECTION = importlib.import_module("audit.migrations.0002_append_only")
GRANTS = importlib.import_module("access.migrations.0001_grants")


class FakeEditor:
    def __init__(self) -> None:
        self.connection = connection


def test_undoing_the_protection_is_refused_while_audit_rows_exist() -> None:
    an_audit_row()
    with as_role("readonly"), pytest.raises(RuntimeError, match="audit_log holds rows"):
        PROTECTION.refuse_if_audit_rows(None, FakeEditor())


def test_undoing_the_protection_is_allowed_when_empty() -> None:
    with as_role("readonly"):
        PROTECTION.refuse_if_audit_rows(None, FakeEditor())


def test_grants_fail_clearly_when_a_role_is_missing() -> None:
    with connection.cursor() as cursor, pytest.raises(RuntimeError, match="tracker_nobody"):
        GRANTS.check_roles_exist(cursor, ["tracker_receiver", "tracker_nobody"])


@pytest.mark.parametrize("name", ['tracker_receiver"; DROP TABLE apps; --', '"quoted"', "Upper"])
def test_grants_refuse_unsafe_role_names_without_showing_them(name: str) -> None:
    with connection.cursor() as cursor, pytest.raises(RuntimeError, match="Not plain role names") as error:
        GRANTS.check_roles_exist(cursor, ["tracker_receiver", name])
    assert name not in str(error.value)
    assert App.objects.model._meta.db_table == "apps"


def test_the_receiver_cannot_use_the_orm_to_insert_events() -> None:
    """Django also reads back db_default columns (received_at) the receiver may not read.
    Step 4 writes with raw SQL; see tracker/README.md."""
    issue = an_issue(an_app())
    with as_role("receiver"), pytest.raises(ProgrammingError, match=DENIED), transaction.atomic():
        an_event(issue)


def test_every_tracker_function_pins_its_search_path() -> None:
    with connection.cursor() as cursor:
        cursor.execute("""SELECT proname, proconfig FROM pg_proc
                          WHERE pronamespace = 'public'::regnamespace ORDER BY proname""")
        functions = dict(cursor.fetchall())
    assert set(functions) == {"apps_counters_never_decrease", "app_keys_stay_revoked", "audit_actor_from_session",
                              "audit_append_only", "event_frames_valid"}
    assert all(config == ["search_path=pg_catalog, pg_temp"] for config in functions.values())
