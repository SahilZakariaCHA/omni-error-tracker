"""Makes the audit tables append-only, even for the owner.

Undoing this is refused while either table holds rows, so a migration can't quietly
reopen the log. The real 6-year guarantee is the write-once export (step 6).
"""

from django.db import migrations

TABLES = ("audit_log", "audit_exports")

FORWARD = """
CREATE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END;
$$;
""" + "".join(
    f"""
CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION audit_append_only();
CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table}
    FOR EACH STATEMENT EXECUTE FUNCTION audit_append_only();
"""
    for table in TABLES
)

REVERSE = "".join(
    f"DROP TRIGGER {table}_no_truncate ON {table};\nDROP TRIGGER {table}_no_change ON {table};\n"
    for table in TABLES
) + "DROP FUNCTION audit_append_only();\n"


def refuse_if_audit_rows(apps, schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        for table in TABLES:
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM {table})")
            if cursor.fetchone()[0]:
                raise RuntimeError(f"{table} holds rows; its protection can't be undone.")


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_audit_log_and_exports")]
    # Undone in reverse order: the row check runs before any trigger is dropped.
    operations = [
        migrations.RunSQL(FORWARD, REVERSE),
        migrations.RunPython(migrations.RunPython.noop, refuse_if_audit_rows),
    ]
