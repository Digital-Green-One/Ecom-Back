from django.db import IntegrityError, transaction

from apps.audit import contracts as audit
from apps.content import selectors
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError


def create(actor: Actor, key: str, data: dict):
    try:
        with transaction.atomic():
            row = selectors.MODELS[key].objects.create(**data)
            audit.record(f"content.{key}.created", key, str(row.pk), after=_plain(data))
    except IntegrityError:
        raise ApiError("CONTENT_SLUG_EXISTS", 409, "That slug is already used.") from None
    return row


def update(actor: Actor, key: str, pk, version: int, changes: dict):
    """Compare-and-set on `version`; a stale version raises StaleVersion (-> 412)."""
    row = selectors.get(key, pk=pk)
    if row is None:
        raise ApiError("CONTENT_NOT_FOUND", 404, "Content not found.")
    before = {k: getattr(row, k) for k in changes}
    for k, v in changes.items():
        setattr(row, k, v)
    try:
        with transaction.atomic():
            row.save_with_version(version)
            audit.record(
                f"content.{key}.updated",
                key,
                str(row.pk),
                before=_plain(before),
                after=_plain(changes),
            )
    except IntegrityError:
        raise ApiError("CONTENT_SLUG_EXISTS", 409, "That slug is already used.") from None
    return row


def _plain(data: dict) -> dict:
    return {k: str(v) for k, v in data.items()}


def delete(actor: Actor, key: str, pk) -> None:
    row = selectors.get(key, pk=pk)
    if row is None:
        raise ApiError("CONTENT_NOT_FOUND", 404, "Content not found.")
    with transaction.atomic():
        before = _plain({f.attname: getattr(row, f.attname) for f in row._meta.concrete_fields})
        row.delete()
        audit.record(f"content.{key}.deleted", key, str(pk), before=before)
