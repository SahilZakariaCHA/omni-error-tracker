"""The audit log (kept 6 years, never deleted by cleanup) and the record of its exports.

Both tables are append-only: no role but the owner holds UPDATE, DELETE or TRUNCATE,
and triggers refuse those even for the owner (migration 0002).
"""

from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now

AUDIT_OUTCOMES = ("allowed", "denied")
SHA256_HEX = r"^[0-9a-f]{64}$"


class AuditLog(models.Model):
    # No foreign keys: a row must outlive whatever it describes.
    # occurred_at and the actor columns are set by a trigger from the database session
    # (audit.actor.set_actor), never from the inserted values (migration 0003).
    occurred_at = models.DateTimeField(db_default=Now())
    actor_subject = models.CharField(max_length=255)
    actor_name = models.CharField(max_length=255)
    actor_role = models.CharField(max_length=50)
    action = models.CharField(max_length=100)
    object_type = models.CharField(max_length=50)
    object_id = models.CharField(max_length=100, blank=True)
    outcome = models.CharField(max_length=10)
    request_id = models.CharField(max_length=64, blank=True)
    # Empty until compliance decides whether to keep it (an open team question).
    client_ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        db_table = "audit_log"
        indexes = [
            models.Index(fields=["occurred_at"], name="audit_log_occurred_at"),
            models.Index(fields=["actor_subject", "occurred_at"], name="audit_log_actor"),
            models.Index(fields=["object_type", "object_id"], name="audit_log_object"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(outcome__in=AUDIT_OUTCOMES), name="audit_log_outcome"),
        ]

    def __str__(self) -> str:
        return f"{self.action} {self.outcome}"


class AuditExport(models.Model):
    """One batch of audit rows copied to write-once storage (step 6), chained by checksum."""

    first_audit_id = models.BigIntegerField(unique=True)
    last_audit_id = models.BigIntegerField()
    s3_object = models.CharField(max_length=1024)
    row_count = models.IntegerField()
    checksum = models.CharField(max_length=64)
    previous_checksum = models.CharField(max_length=64, null=True, blank=True)
    exported_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "audit_exports"
        constraints = [
            models.CheckConstraint(condition=Q(last_audit_id__gte=F("first_audit_id")), name="audit_exports_range"),
            models.CheckConstraint(condition=Q(row_count__gt=0), name="audit_exports_row_count"),
            models.CheckConstraint(condition=Q(checksum__regex=SHA256_HEX), name="audit_exports_checksum"),
            models.CheckConstraint(
                condition=Q(previous_checksum__isnull=True) | Q(previous_checksum__regex=SHA256_HEX),
                name="audit_exports_previous_checksum",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.first_audit_id}-{self.last_audit_id}"
