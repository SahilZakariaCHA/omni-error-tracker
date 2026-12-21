from django.db import migrations

FORWARD = """
ALTER TABLE alert_log
    ADD CONSTRAINT alert_log_issue FOREIGN KEY (issue_id) REFERENCES issues (id) ON DELETE SET NULL;
"""
REVERSE = "ALTER TABLE alert_log DROP CONSTRAINT alert_log_issue;"


class Migration(migrations.Migration):
    dependencies = [("alerts", "0002_alert_log_issue_set_null"), ("errors", "0008_database_rules")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
