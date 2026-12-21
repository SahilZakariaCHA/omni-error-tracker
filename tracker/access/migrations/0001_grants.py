"""What each database role may do: only the columns it needs (docs/plans/step-3.md, section 4).

Roles are created outside Django, so this fails with a clear message if one is missing.
Once deployed, a change to the map is a new migration; tests check the result exactly.
"""

import re

from django.conf import settings
from django.db import migrations

ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
ALL_TABLES = ("apps", "app_keys", "issues", "events", "issue_hourly_counts",
              "alert_rules", "alert_log", "audit_log", "audit_exports")
COUNTERS = "scrubbed_count, invalid_report_count, app_mismatch_count"
# Everything in app_keys except key_hash: only the receiver's lookup needs the hash.
KEY_COLUMNS_WITHOUT_HASH = ("id, app_id, environment, key_prefix, hash_scheme, created_at, created_by, "
                            "revoked_at, revoked_by")
TABLES_WITHOUT_KEYS = ", ".join(table for table in ALL_TABLES if table != "app_keys")

GRANTS = {
    "receiver": [
        f"SELECT (id, name, active, {COUNTERS}), UPDATE ({COUNTERS}) ON apps",
        "SELECT (id, app_id, environment, key_hash, revoked_at) ON app_keys",
        ("SELECT (id, app_id, environment, fingerprint, status, event_count, last_seen), "
        "INSERT (app_id, environment, fingerprint, error_type, first_seen, last_seen), "
        "UPDATE (event_count, last_seen, status, resolved_at, resolved_by, regressed_at) ON issues"),
        # ON CONFLICT on the event_id index needs SELECT on its columns. received_at is the server's.
        ("SELECT (id, app_id, environment, event_id), "
        "INSERT (issue_id, app_id, environment, event_id, task, route, frames, timestamp, scrubbed) ON events"),
    ],
    "screens": [
        "SELECT, INSERT (name, display_name, active), UPDATE (display_name, active) ON apps",
        (f"SELECT ({KEY_COLUMNS_WITHOUT_HASH}), "
        "INSERT (app_id, environment, key_hash, key_prefix, hash_scheme, created_by), "
        "UPDATE (revoked_at, revoked_by) ON app_keys"),
        "SELECT, UPDATE (status, resolved_at, resolved_by) ON issues",
        "SELECT ON events, issue_hourly_counts, alert_log, audit_exports",
        ("SELECT, INSERT (kind, app_id, environment, enabled, spike_multiplier, spike_min_count, cooldown_hours, "
        "updated_by), UPDATE (enabled, spike_multiplier, spike_min_count, cooldown_hours, updated_at, updated_by) "
        "ON alert_rules"),
        # The actor and the time come from the session (audit migration 0003), never from screens.
        "SELECT, INSERT (action, object_type, object_id, outcome, request_id, client_ip) ON audit_log",
    ],
    "worker": [
        "SELECT (id, name, display_name, active) ON apps",
        "SELECT (id, app_id, environment, error_type, status, first_seen, last_seen, regressed_at) ON issues",
        "SELECT (id, issue_id, received_at) ON events",
        "SELECT, INSERT (issue_id, hour, count), UPDATE (count) ON issue_hourly_counts",
        "SELECT ON alert_rules, audit_log",
        ("SELECT, INSERT (issue_id, rule_id, kind, window_start, status), UPDATE (status, attempts, sent_at) "
        "ON alert_log"),
        ("SELECT, INSERT (first_audit_id, last_audit_id, s3_object, row_count, checksum, previous_checksum) "
        "ON audit_exports"),
    ],
    "cleanup": [
        # Deleting an issue cascades to its counts and empties alert_log.issue in the database.
        "SELECT (id, issue_id, received_at), DELETE ON events",
        "SELECT (id, last_seen), DELETE ON issues",
        "SELECT (id, hour), DELETE ON issue_hourly_counts",
        "SELECT (id, created_at), DELETE ON alert_log",
    ],
    "readonly": [
        f"SELECT ON {TABLES_WITHOUT_KEYS}",
        f"SELECT ({KEY_COLUMNS_WITHOUT_HASH}) ON app_keys",
    ],
}


def check_roles_exist(cursor, names) -> None:
    bad = sorted(name for name in names if not ROLE_NAME.fullmatch(name))
    if bad:
        raise RuntimeError(f"Not plain role names: {len(bad)} configured name(s); check TRACKER_ROLE_*.")
    cursor.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", [list(names)])
    missing = sorted(set(names) - {row[0] for row in cursor.fetchall()})
    if missing:
        raise RuntimeError(
            f"Database roles missing: {', '.join(missing)}. Create them before migrating "
            "(locally docker/postgres/init; in production, the ops runbook)."
        )


def role_names() -> dict[str, str]:
    return {role: settings.TRACKER_DB_ROLES[role] for role in GRANTS}


def grant(apps, schema_editor) -> None:
    names = role_names()
    with schema_editor.connection.cursor() as cursor:
        check_roles_exist(cursor, names.values())
        for role, statements in GRANTS.items():
            for statement in statements:
                cursor.execute(f"GRANT {statement} TO {schema_editor.quote_name(names[role])}")


def revoke(apps, schema_editor) -> None:
    names = role_names()
    with schema_editor.connection.cursor() as cursor:
        check_roles_exist(cursor, names.values())
        for name in names.values():
            cursor.execute(f"REVOKE ALL ON {', '.join(ALL_TABLES)} FROM {schema_editor.quote_name(name)}")


class Migration(migrations.Migration):
    dependencies = [
        ("errors", "0008_database_rules"),
        ("alerts", "0003_alert_log_issue_fk"),
        ("audit", "0003_actor_from_session"),
    ]
    operations = [migrations.RunPython(grant, revoke)]
