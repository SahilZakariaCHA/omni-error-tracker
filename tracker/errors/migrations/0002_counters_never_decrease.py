from django.db import migrations

FORWARD = """
CREATE FUNCTION apps_counters_never_decrease() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.scrubbed_count < OLD.scrubbed_count
       OR NEW.invalid_report_count < OLD.invalid_report_count
       OR NEW.app_mismatch_count < OLD.app_mismatch_count THEN
        RAISE EXCEPTION 'apps counters only go up' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER apps_counters_never_decrease
    BEFORE UPDATE ON apps FOR EACH ROW EXECUTE FUNCTION apps_counters_never_decrease();
"""

REVERSE = """
DROP TRIGGER apps_counters_never_decrease ON apps;
DROP FUNCTION apps_counters_never_decrease();
"""


class Migration(migrations.Migration):
    dependencies = [("errors", "0001_apps_and_keys")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
