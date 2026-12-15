"""Append-only tables: a database trigger (see migration 0002) rejects UPDATE/DELETE/TRUNCATE.

These models deliberately do not extend `apps.kernel.models.BaseModel`: the
`created_at`/`updated_at` pair is meaningless for rows that can never change, so each row
carries a single `at` instead.
"""

import uuid

from django.db import models


class AuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor_id = models.UUIDField(null=True, blank=True)
    actor_role = models.CharField(max_length=64, blank=True)
    action = models.CharField(max_length=128)
    entity_type = models.CharField(max_length=64)
    entity_id = models.CharField(max_length=64)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    ip = models.CharField(max_length=45, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["entity_type", "entity_id", "at"], name="audit_log_entity_idx"),
            models.Index(fields=["actor_id", "at"], name="audit_log_actor_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.action} {self.entity_type}:{self.entity_id}"


class EntityRevision(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entity_type = models.CharField(max_length=64)
    entity_id = models.CharField(max_length=64)
    version = models.BigIntegerField()
    snapshot = models.JSONField()
    actor_id = models.UUIDField(null=True, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["entity_type", "entity_id", "version"], name="audit_revision_unique_version"
            )
        ]

    def __str__(self) -> str:
        return f"{self.entity_type}:{self.entity_id} v{self.version}"
