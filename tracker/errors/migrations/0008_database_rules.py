"""Rules the database enforces itself: count cascade, frame shape, and keys staying revoked."""

from django.db import migrations

FORWARD = """
ALTER TABLE issue_hourly_counts
    ADD CONSTRAINT issue_hourly_counts_issue FOREIGN KEY (issue_id) REFERENCES issues (id) ON DELETE CASCADE;

-- Each frame is exactly the contract's frame: file, function, line, in_app, with their types and limits.
CREATE FUNCTION event_frames_valid(frames jsonb) RETURNS boolean LANGUAGE plpgsql IMMUTABLE
    SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    frame jsonb;
BEGIN
    IF jsonb_typeof(frames) IS DISTINCT FROM 'array' THEN
        RETURN false;
    END IF;
    IF jsonb_array_length(frames) > 50 THEN
        RETURN false;
    END IF;
    FOR frame IN SELECT value FROM jsonb_array_elements(frames) LOOP
        IF jsonb_typeof(frame) <> 'object' THEN
            RETURN false;
        END IF;
        IF (SELECT array_agg(key ORDER BY key) FROM jsonb_object_keys(frame) AS key)
           IS DISTINCT FROM ARRAY['file', 'function', 'in_app', 'line'] THEN
            RETURN false;
        END IF;
        IF jsonb_typeof(frame -> 'file') <> 'string'
           OR jsonb_typeof(frame -> 'function') <> 'string'
           OR jsonb_typeof(frame -> 'in_app') <> 'boolean' THEN
            RETURN false;
        END IF;
        -- The contract's limits: file <= 200 and function <= 128 characters.
        IF char_length(frame ->> 'file') > 200 OR char_length(frame ->> 'function') > 128 THEN
            RETURN false;
        END IF;
        -- line is null, or a whole number from 1 to 9999999 (no fractions, signs or exponents).
        IF jsonb_typeof(frame -> 'line') <> 'null' THEN
            IF jsonb_typeof(frame -> 'line') <> 'number' THEN
                RETURN false;
            END IF;
            IF (frame ->> 'line') !~ '^[1-9][0-9]{0,6}$' THEN
                RETURN false;
            END IF;
        END IF;
    END LOOP;
    RETURN true;
END;
$$;
ALTER TABLE events DROP CONSTRAINT events_frames_array;
ALTER TABLE events ADD CONSTRAINT events_frames_valid CHECK (event_frames_valid(frames));

CREATE FUNCTION app_keys_stay_revoked() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF OLD.revoked_at IS NOT NULL
       AND (NEW.revoked_at IS DISTINCT FROM OLD.revoked_at OR NEW.revoked_by IS DISTINCT FROM OLD.revoked_by) THEN
        RAISE EXCEPTION 'a revoked key stays revoked' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER app_keys_stay_revoked BEFORE UPDATE ON app_keys
    FOR EACH ROW EXECUTE FUNCTION app_keys_stay_revoked();
"""

REVERSE = """
DROP TRIGGER app_keys_stay_revoked ON app_keys;
DROP FUNCTION app_keys_stay_revoked();
ALTER TABLE events DROP CONSTRAINT events_frames_valid;
ALTER TABLE events
    ADD CONSTRAINT events_frames_array
    CHECK (CASE WHEN jsonb_typeof(frames) = 'array' THEN jsonb_array_length(frames) <= 50 ELSE false END);
DROP FUNCTION event_frames_valid(jsonb);
ALTER TABLE issue_hourly_counts DROP CONSTRAINT issue_hourly_counts_issue;
"""


class Migration(migrations.Migration):
    dependencies = [("errors", "0007_hourly_counts_cascade")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
