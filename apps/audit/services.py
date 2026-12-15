"""Audit writes. Both functions only INSERT, in the caller's transaction (no commit handling)."""

from apps.audit.models import AuditLog, EntityRevision
from apps.kernel.context import get_context
from apps.kernel.jsonutil import to_jsonable


def record(
    action: str,
    entity_type: str,
    entity_id: str,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    before = to_jsonable(before)
    after = to_jsonable(after)
    ctx = get_context()
    AuditLog.objects.create(
        actor_id=ctx.actor_id,
        actor_role=ctx.actor_role,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        before=before,
        after=after,
        request_id=ctx.request_id,
        ip=ctx.ip,
    )


def snapshot_revision(entity_type: str, entity_id: str, version: int, snapshot: dict) -> None:
    snapshot = to_jsonable(snapshot)
    EntityRevision.objects.create(
        entity_type=entity_type,
        entity_id=entity_id,
        version=version,
        snapshot=snapshot,
        actor_id=get_context().actor_id,
    )
