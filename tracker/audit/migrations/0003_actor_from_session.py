"""Audit rows take their actor and time from the database session, never from the insert.

Step 8 sets the actor once per request transaction from the authenticated Identity session
(audit.actor.set_actor). A row inserted without that is refused.
"""

import importlib

from django.db import migrations

# Same rule as 0002: no audit trigger comes off while the audit tables hold rows.
refuse_if_audit_rows = importlib.import_module("audit.migrations.0002_append_only").refuse_if_audit_rows

FORWARD = """
CREATE FUNCTION audit_actor_from_session() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    NEW.actor_subject := nullif(current_setting('tracker.actor_subject', true), '');
    NEW.actor_name := nullif(current_setting('tracker.actor_name', true), '');
    NEW.actor_role := nullif(current_setting('tracker.actor_role', true), '');
    IF NEW.actor_subject IS NULL OR NEW.actor_name IS NULL OR NEW.actor_role IS NULL THEN
        RAISE EXCEPTION 'audit actor is not set for this transaction' USING ERRCODE = 'check_violation';
    END IF;
    NEW.occurred_at := statement_timestamp();
    RETURN NEW;
END;
$$;
CREATE TRIGGER audit_log_actor_from_session BEFORE INSERT ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_actor_from_session();
"""

REVERSE = """
DROP TRIGGER audit_log_actor_from_session ON audit_log;
DROP FUNCTION audit_actor_from_session();
"""


class Migration(migrations.Migration):
    dependencies = [("audit", "0002_append_only")]
    # Undone in reverse order: the row check runs before the trigger is dropped.
    operations = [
        migrations.RunSQL(FORWARD, REVERSE),
        migrations.RunPython(migrations.RunPython.noop, refuse_if_audit_rows),
    ]
