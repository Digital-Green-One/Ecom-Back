import uuid

from django.db import models
from django.utils import timezone

from apps.kernel.idempotency import IdempotencyKey
from apps.kernel.outbox import InboxEvent, OutboxEvent

__all__ = [
    "BaseModel",
    "IdempotencyKey",
    "InboxEvent",
    "OutboxEvent",
    "StaleVersion",
    "VersionedModel",
]

MAX_VERSION = 2**63 - 1  # BigIntegerField upper bound


class StaleVersion(Exception):
    """The row was changed by someone else since it was read."""


class BaseModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class VersionedModel(BaseModel):
    """Optimistic concurrency: `save_with_version` is a compare-and-set on `version`."""

    version = models.BigIntegerField(default=1)

    class Meta:
        abstract = True

    def save_with_version(self, expected_version: int) -> None:
        """Persist this row only if its stored version is still `expected_version`.

        Increments the version on success; raises `StaleVersion` otherwise.
        """
        if expected_version >= MAX_VERSION:
            # No next version fits a BigIntegerField (and the bound UPDATE value would overflow).
            raise StaleVersion(f"{type(self).__name__} {self.pk} cannot advance past {MAX_VERSION}")
        self.updated_at = timezone.now()
        values = {
            field.attname: getattr(self, field.attname)
            for field in self._meta.concrete_fields
            if not field.primary_key and field.name not in ("created_at", "version")
        }
        updated = (
            type(self)
            ._base_manager.filter(pk=self.pk, version=expected_version)
            .update(version=expected_version + 1, **values)
        )
        if not updated:
            raise StaleVersion(
                f"{type(self).__name__} {self.pk} is not at version {expected_version}"
            )
        self.version = expected_version + 1
