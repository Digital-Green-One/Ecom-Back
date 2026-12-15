"""Public surface of the audit module. Other modules import only from here.

Both calls must run inside the caller's `transaction.atomic()` so the audit row commits or rolls
back together with the state change it describes.
"""

from modules.audit import services

__all__ = ["record", "snapshot_revision"]


def record(
    action: str,
    entity_type: str,
    entity_id: str,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    """Append an audit entry; actor, role, request id and IP come from the request context."""
    services.record(action, entity_type, entity_id, before=before, after=after)


def snapshot_revision(entity_type: str, entity_id: str, version: int, snapshot: dict) -> None:
    """Store the full state of an entity at `version`; (type, id, version) is unique."""
    services.snapshot_revision(entity_type, entity_id, version, snapshot)
