"""Apps, their keys, issues and events. The database enforces the rules (see docs/plans/step-3.md)."""

from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from .keys import HASH_SCHEME

# The contract's environments (contract/v1/report.schema.json); a test checks they match.
ENVIRONMENTS = ("production", "staging", "development")
# The contract's app pattern, in a form Postgres and Python read the same way.
APP_NAME_PATTERN = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
APP_NAME_MAX_LENGTH = 64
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
