"""Apps, their keys, issues and events. The database enforces the rules (see docs/plans/step-3.md)."""

from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now

from .keys import HASH_SCHEME

# The contract's environments (contract/v1/report.schema.json); a test checks they match.
ENVIRONMENTS = ("production", "staging", "development")
# The contract's app pattern, in a form Postgres and Python read the same way.
APP_NAME_PATTERN = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
APP_NAME_MAX_LENGTH = 64
ISSUE_STATUSES = ("unresolved", "resolved", "ignored")
SUBJECT_MAX_LENGTH = 255


class App(models.Model):
    name = models.CharField(max_length=APP_NAME_MAX_LENGTH, unique=True)
    display_name = models.CharField(max_length=200)
    active = models.BooleanField(db_default=True)
    # These only go up. A trigger refuses any update that lowers one (migration 0002).
    scrubbed_count = models.BigIntegerField(db_default=0)
    invalid_report_count = models.BigIntegerField(db_default=0)
    app_mismatch_count = models.BigIntegerField(db_default=0)
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "apps"
        constraints = [
            models.CheckConstraint(condition=Q(name__regex=APP_NAME_PATTERN), name="apps_name_format"),
            models.CheckConstraint(
                condition=Q(scrubbed_count__gte=0, invalid_report_count__gte=0, app_mismatch_count__gte=0),
                name="apps_counters_not_negative",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class AppKey(models.Model):
    app = models.ForeignKey(App, on_delete=models.PROTECT, related_name="keys")
    environment = models.CharField(max_length=20)
    # HMAC-SHA256 of the key with KEY_HASH_SECRET, as lowercase hex. The key itself is never stored.
    key_hash = models.CharField(max_length=64, unique=True)
    key_prefix = models.CharField(max_length=8)
    hash_scheme = models.CharField(max_length=32, db_default=HASH_SCHEME)
    created_at = models.DateTimeField(db_default=Now())
    created_by = models.CharField(max_length=SUBJECT_MAX_LENGTH)
    # Once set, these never change: a revoked key can't be reactivated (trigger, migration 0008).
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.CharField(max_length=SUBJECT_MAX_LENGTH, null=True, blank=True)

    class Meta:
        db_table = "app_keys"
        indexes = [models.Index(fields=["app", "environment"], name="app_keys_app_env")]
        constraints = [
            models.CheckConstraint(condition=Q(environment__in=ENVIRONMENTS), name="app_keys_environment"),
            models.CheckConstraint(condition=Q(key_hash__regex=r"^[0-9a-f]{64}$"), name="app_keys_hash_format"),
            models.CheckConstraint(
                condition=Q(revoked_at__isnull=True, revoked_by__isnull=True)
                | Q(revoked_at__isnull=False, revoked_by__isnull=False),
                name="app_keys_revoked_when_and_who",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.app_id}/{self.environment}/{self.key_prefix}"


class Issue(models.Model):
    """One kind of error in one app and environment, found by its fingerprint."""

    app = models.ForeignKey(App, on_delete=models.PROTECT, related_name="issues")
    environment = models.CharField(max_length=20)
    fingerprint = models.CharField(max_length=67)
    error_type = models.CharField(max_length=200)
    status = models.CharField(max_length=20, db_default="unresolved")
    first_seen = models.DateTimeField(db_default=Now())
    last_seen = models.DateTimeField(db_default=Now())
    event_count = models.BigIntegerField(db_default=0)
    # A regression reopens a resolved issue, so it must clear both (step 4).
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.CharField(max_length=SUBJECT_MAX_LENGTH, null=True, blank=True)
    regressed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "issues"
        indexes = [
            models.Index(fields=["app", "environment", "status", "last_seen"], name="issues_list"),
            models.Index(fields=["last_seen"], name="issues_last_seen"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["app", "environment", "fingerprint"], name="issues_one_per_fingerprint"),
            # Lets events point at (issue, app, environment) together (migration 0004).
            models.UniqueConstraint(fields=["id", "app", "environment"], name="issues_id_app_environment"),
            models.CheckConstraint(condition=Q(environment__in=ENVIRONMENTS), name="issues_environment"),
            models.CheckConstraint(condition=Q(status__in=ISSUE_STATUSES), name="issues_status"),
            models.CheckConstraint(condition=Q(fingerprint__regex=r"^v1:[0-9a-f]{64}$"), name="issues_fingerprint_format"),
            models.CheckConstraint(condition=Q(first_seen__lte=F("last_seen")), name="issues_seen_in_order"),
            models.CheckConstraint(condition=Q(event_count__gte=0), name="issues_event_count_not_negative"),
            models.CheckConstraint(
                condition=Q(status="resolved", resolved_at__isnull=False, resolved_by__isnull=False)
                | (~Q(status="resolved") & Q(resolved_at__isnull=True, resolved_by__isnull=True)),
                name="issues_resolved_when_marked",
            ),
        ]

    def __str__(self) -> str:
        return self.fingerprint


class Event(models.Model):
    """One report. Holds only contract fields; nothing else from the sender is kept."""

    # The database checks these through one foreign key on (issue, app, environment),
    # immediate and restrictive, so an event always matches its issue (migration 0004).
    issue = models.ForeignKey(Issue, on_delete=models.PROTECT, db_constraint=False, db_index=False,
                              related_name="events")
    app = models.ForeignKey(App, on_delete=models.PROTECT, db_constraint=False, db_index=False,
                            related_name="+")
    environment = models.CharField(max_length=20)
    event_id = models.UUIDField(null=True, blank=True)
    task = models.CharField(max_length=200, null=True, blank=True)
    route = models.CharField(max_length=300, null=True, blank=True)
    # An array of at most 50 frames, each exactly the contract's four keys (migration 0008).
    frames = models.JSONField()
    timestamp = models.DateTimeField()
    received_at = models.DateTimeField(db_default=Now())
    scrubbed = models.BooleanField(db_default=False)

    class Meta:
        db_table = "events"
        indexes = [
            models.Index(fields=["issue", "received_at"], name="events_issue_received"),
            models.Index(fields=["received_at"], name="events_received_at"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["app", "environment", "event_id"], condition=Q(event_id__isnull=False),
                name="events_event_id_once",
            ),
        ]

    def __str__(self) -> str:
        return f"event {self.pk}"


class IssueHourlyCount(models.Model):
    """Events per issue per hour, for the issue chart and the spike rule (step 6)."""

    # The database deletes counts with their issue (ON DELETE CASCADE, migration 0008), so
    # cleanup can delete an expired issue in one statement. A chart goes with its issue.
    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, db_constraint=False, db_index=False,
                              related_name="hourly_counts")
    # On the hour exactly (checked in migration 0006, independent of the session time zone).
    hour = models.DateTimeField()
    count = models.BigIntegerField(db_default=0)

    class Meta:
        db_table = "issue_hourly_counts"
        indexes = [models.Index(fields=["hour"], name="issue_hourly_counts_hour")]
        constraints = [
            models.UniqueConstraint(fields=["issue", "hour"], name="issue_hourly_counts_one_per_hour"),
            models.CheckConstraint(condition=Q(count__gte=0), name="issue_hourly_counts_not_negative"),
        ]

    def __str__(self) -> str:
        return f"{self.issue_id} @ {self.hour}"
