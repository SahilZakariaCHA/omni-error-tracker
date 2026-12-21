from django.db import migrations

FORWARD = """
ALTER TABLE events
    ADD CONSTRAINT events_match_their_issue
    FOREIGN KEY (issue_id, app_id, environment) REFERENCES issues (id, app_id, environment)
    ON DELETE RESTRICT;
ALTER TABLE events
    ADD CONSTRAINT events_frames_array
    CHECK (CASE WHEN jsonb_typeof(frames) = 'array' THEN jsonb_array_length(frames) <= 50 ELSE false END);
"""

REVERSE = """
ALTER TABLE events DROP CONSTRAINT events_frames_array;
ALTER TABLE events DROP CONSTRAINT events_match_their_issue;
"""


class Migration(migrations.Migration):
    dependencies = [("errors", "0003_issues_and_events")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
