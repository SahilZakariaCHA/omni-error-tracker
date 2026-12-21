"""What each database role may do (docs/plans/step-3.md, section 4).

Roles are created outside Django, so this fails with a clear message if one is missing.
Frozen here on purpose: a change to the map is a new migration, and tests check the result.
"""

from django.conf import settings
from django.db import migrations

COUNTERS = "app_mismatch_count, invalid_report_count, scrubbed_count"
ALL_TABLES = ("apps", "app_keys", "issues", "events", "issue_hourly_counts",
              "alert_rules", "alert_log", "audit_log", "audit_exports")

GRANTS = {
    "receiver": [
        "SELECT ON apps", f"UPDATE ({COUNTERS}) ON apps",
        "SELECT ON app_keys",
        "SELECT, INSERT, UPDATE ON issues",
        # ON CONFLICT on the event_id index needs SELECT on its columns; frames, route and task stay unreadable.
        "INSERT, SELECT (id, app_id, environment, event_id) ON events",
    ],
    "screens": [
        "SELECT ON " + ", ".join(ALL_TABLES),
        "INSERT, UPDATE (display_name, active) ON apps",
        "INSERT, UPDATE (revoked_at, revoked_by) ON app_keys",
        "UPDATE (status, resolved_at, resolved_by) ON issues",
        "INSERT, UPDATE ON alert_rules",
        "INSERT ON audit_log",
    ],
    "worker": [
        "SELECT ON apps, issues, events, alert_rules, audit_log",
        "SELECT, INSERT, UPDATE ON issue_hourly_counts, alert_log",
        "SELECT, INSERT ON audit_exports",
    ],
    "cleanup": [
        "SELECT, DELETE ON events, issues, issue_hourly_counts, alert_log",
        "UPDATE (issue_id) ON alert_log",
    ],
    "readonly": ["SELECT ON " + ", ".join(ALL_TABLES)],
}


def check_roles_exist(cursor, names) -> None:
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
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        check_roles_exist(cursor, names.values())
        for role, statements in GRANTS.items():
            for statement in statements:
                cursor.execute(f"GRANT {statement} TO {quote(names[role])}")


def revoke(apps, schema_editor) -> None:
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        for name in role_names().values():
            cursor.execute(f"REVOKE ALL ON {', '.join(ALL_TABLES)} FROM {quote(name)}")


class Migration(migrations.Migration):
    dependencies = [
        ("errors", "0006_hour_on_the_hour"),
        ("alerts", "0001_alert_rules_and_log"),
        ("audit", "0002_append_only"),
    ]
    operations = [migrations.RunPython(grant, revoke)]
