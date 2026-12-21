from django.db import migrations

# Epoch seconds, so the check means the same whatever the session's time zone.
FORWARD = """
ALTER TABLE issue_hourly_counts
    ADD CONSTRAINT issue_hourly_counts_on_the_hour CHECK (mod(EXTRACT(EPOCH FROM hour), 3600) = 0);
"""
REVERSE = "ALTER TABLE issue_hourly_counts DROP CONSTRAINT issue_hourly_counts_on_the_hour;"


class Migration(migrations.Migration):
    dependencies = [("errors", "0005_issue_hourly_counts")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
