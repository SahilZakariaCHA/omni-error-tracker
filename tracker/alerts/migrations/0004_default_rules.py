"""One alert rule per scope, and the three default rules (step 6, D4).

The rules come after the indexes, which decide what is already there: a rule that staff have changed, or a
default from an earlier run of this migration, is left as it is. Going back drops only the indexes. The
rules stay, because an alert may refer to one and staff may have changed it.
"""

from django.db import migrations, models

DEFAULT_RULES = """
INSERT INTO alert_rules (kind, environment, spike_multiplier, spike_min_count, cooldown_hours, updated_by)
VALUES ('new_issue', 'production', NULL, NULL, DEFAULT, 'system'),
       ('regression', 'production', NULL, NULL, 24, 'system'),
       ('spike', 'production', 5, 20, 6, 'system')
ON CONFLICT (kind, environment) WHERE app_id IS NULL DO NOTHING
"""


class Migration(migrations.Migration):
    dependencies = [("alerts", "0003_alert_log_issue_fk")]
    operations = [
        migrations.AddConstraint(
            model_name="alertrule",
            constraint=models.UniqueConstraint(
                condition=models.Q(app__isnull=True), fields=("kind", "environment"),
                name="alert_rules_one_for_all_apps"),
        ),
        migrations.AddConstraint(
            model_name="alertrule",
            constraint=models.UniqueConstraint(
                condition=models.Q(app__isnull=False), fields=("kind", "app", "environment"),
                name="alert_rules_one_per_app"),
        ),
        migrations.RunSQL(DEFAULT_RULES, migrations.RunSQL.noop),
    ]
