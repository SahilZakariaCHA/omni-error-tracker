"""Alert rules and the log of alerts sent (step 7 sends them; step 3 only stores them)."""

from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from errors.models import ENVIRONMENTS, SUBJECT_MAX_LENGTH, App, Issue

ALERT_KINDS = ("new_issue", "regression", "spike")
ALERT_STATUSES = ("pending", "sent", "failed", "suppressed")
DEFAULT_COOLDOWN_HOURS = 24


class AlertRule(models.Model):
    kind = models.CharField(max_length=20)
    # Empty means every app.
    app = models.ForeignKey(App, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    environment = models.CharField(max_length=20, db_default="production")
    enabled = models.BooleanField(db_default=True)
    spike_multiplier = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    spike_min_count = models.IntegerField(null=True, blank=True)
    cooldown_hours = models.IntegerField(db_default=DEFAULT_COOLDOWN_HOURS)
    updated_at = models.DateTimeField(db_default=Now())
    updated_by = models.CharField(max_length=SUBJECT_MAX_LENGTH)

    class Meta:
        db_table = "alert_rules"
        constraints = [
            # One rule per scope, or the jobs couldn't tell which applies.
            models.UniqueConstraint(fields=["kind", "environment"], condition=Q(app__isnull=True),
                                    name="alert_rules_one_for_all_apps"),
            models.UniqueConstraint(fields=["kind", "app", "environment"], condition=Q(app__isnull=False),
                                    name="alert_rules_one_per_app"),
            models.CheckConstraint(condition=Q(kind__in=ALERT_KINDS), name="alert_rules_kind"),
            models.CheckConstraint(condition=Q(environment__in=ENVIRONMENTS), name="alert_rules_environment"),
            models.CheckConstraint(
                condition=(Q(spike_multiplier__isnull=True) | Q(spike_multiplier__gt=0))
                & (Q(spike_min_count__isnull=True) | Q(spike_min_count__gt=0))
                & Q(cooldown_hours__gt=0),
                name="alert_rules_thresholds_positive",
            ),
            models.CheckConstraint(
                condition=~Q(kind="spike") | Q(spike_multiplier__isnull=False, spike_min_count__isnull=False),
                name="alert_rules_spike_has_thresholds",
            ),
        ]

    def __str__(self) -> str:
        return self.kind


class AlertLog(models.Model):
    # The database empties this when its issue is deleted (ON DELETE SET NULL, migration 0003),
    # so the record of what was sent outlives the issue.
    issue = models.ForeignKey(Issue, on_delete=models.SET_NULL, null=True, blank=True, db_constraint=False,
                              db_index=False, related_name="+")
    rule = models.ForeignKey(AlertRule, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    kind = models.CharField(max_length=20)
    window_start = models.DateTimeField()
    status = models.CharField(max_length=20, db_default="pending")
    attempts = models.IntegerField(db_default=0)
    created_at = models.DateTimeField(db_default=Now())
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "alert_log"
        indexes = [models.Index(fields=["created_at"], name="alert_log_created_at")]
        constraints = [
            # Two workers can't send the same alert twice.
            models.UniqueConstraint(fields=["issue", "kind", "window_start"], name="alert_log_once_per_window"),
            models.CheckConstraint(condition=Q(kind__in=ALERT_KINDS), name="alert_log_kind"),
            models.CheckConstraint(condition=Q(status__in=ALERT_STATUSES), name="alert_log_status"),
            models.CheckConstraint(condition=Q(attempts__gte=0), name="alert_log_attempts_not_negative"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.window_start}"
