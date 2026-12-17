"""Bookkeeping for imports: which source row became which target row (makes re-runs no-ops)."""

import uuid

from django.db import models

from apps.kernel.models import BaseModel


class ImportMapping(BaseModel):
    source = models.CharField(max_length=40)  # e.g. "ecom-main"
    source_pk = models.CharField(max_length=100)
    target_type = models.CharField(max_length=30)  # brand, category, product, variant, stock, ...
    target_id = models.UUIDField(default=uuid.uuid4)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "source_pk", "target_type"], name="uniq_import_mapping"
            )
        ]

    def __str__(self) -> str:
        return f"{self.source}:{self.target_type}:{self.source_pk} -> {self.target_id}"


class ArchivedOrder(BaseModel):
    """Read-only history of an old-shop order (as received; never re-created as a live order)."""

    source = models.CharField(max_length=40)
    source_pk = models.CharField(max_length=100)
    user_id = models.UUIDField(null=True, blank=True)
    payload = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source", "source_pk"], name="uniq_archived_order")
        ]
