"""Internal staff notes on orders. Staff roles only, scoped exactly like order reads (an order
outside the caller's scope is 404, so is every note on it); customers get 404 as well and so
never learn notes exist. Notes are append-only; admins and managers may hide one with a reason.
"""

from django.db import transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.identity import contracts as identity
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.outbox import publish_event
from apps.ordering import selectors
from apps.ordering.models import OrderNote

NOTE_ROLES = ("cashier", "warehouse", "support", "manager", "finance", "admin")
HIDE_ROLES = ("admin", "manager")
MAX_LENGTH = 2000
MAX_LISTED = 200


class NoteNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("NOTE_NOT_FOUND", 404, "Note not found.")


def _order_for_staff(actor: Actor, order_id):
    """The order, or 404 for customers and for orders outside the actor's scope."""
    if not actor.has_role(*NOTE_ROLES):
        raise selectors.OrderNotFound()
    return selectors.get_order(actor, order_id)


def list_notes(actor: Actor, order_id) -> list[tuple[OrderNote, str]]:
    """Notes of an order with the author's name, pinned first then newest first. Hidden notes
    are only returned to admins and managers."""
    order = _order_for_staff(actor, order_id)
    queryset = OrderNote.objects.filter(order_id=order.pk)
    if not actor.has_role(*HIDE_ROLES):
        queryset = queryset.filter(hidden_at__isnull=True)
    rows = list(queryset[:MAX_LISTED])
    return attach_names(rows)


def attach_names(rows: list[OrderNote]) -> list[tuple[OrderNote, str]]:
    names = identity.display_names({n.author_id for n in rows})
    return [(n, names.get(n.author_id, "")) for n in rows]


def add_note(actor: Actor, order_id, body: str, pinned: bool = False) -> tuple[OrderNote, str]:
    order = _order_for_staff(actor, order_id)
    body = body.strip()
    if not 1 <= len(body) <= MAX_LENGTH:
        raise ApiError("VALIDATION_ERROR", 400, f"A note is 1 to {MAX_LENGTH} characters.")
    with transaction.atomic():
        note = OrderNote.objects.create(
            order_id=order.pk, author_id=actor.user_id, body=body, pinned=pinned
        )
        audit.record(
            "ordering.order.note_added",
            "order",
            str(order.pk),
            after={"note_id": str(note.pk), "pinned": pinned},
        )
        publish_event(
            "order.note_added",
            1,
            "order",
            order.pk,
            {"order_id": order.pk, "note_id": note.pk, "author_id": actor.user_id},
        )  # no text: events stay free of free-form staff remarks
    return attach_names([note])[0]


def hide_note(actor: Actor, order_id, note_id, reason: str) -> tuple[OrderNote, str]:
    """Admin/manager: hide a note with a reason. Repeating is a no-op."""
    order = _order_for_staff(actor, order_id)
    if not actor.has_role(*HIDE_ROLES):
        raise ApiError("FORBIDDEN", 403, "Only a manager or admin may hide notes.")
    reason = reason.strip()
    if not reason:
        raise ApiError("VALIDATION_ERROR", 400, "A reason is required.")
    try:
        with transaction.atomic():
            note = OrderNote.objects.select_for_update().get(pk=note_id, order_id=order.pk)
            if note.hidden_at is None:
                note.hidden_at = timezone.now()
                note.hidden_by = actor.user_id
                note.hidden_reason = reason[:255]
                note.save(update_fields=["hidden_at", "hidden_by", "hidden_reason", "updated_at"])
                audit.record(
                    "ordering.order.note_hidden",
                    "order",
                    str(order.pk),
                    before={"note_id": str(note.pk)},
                    after={"note_id": str(note.pk), "reason": note.hidden_reason},
                )
    except (OrderNote.DoesNotExist, ValueError, TypeError):
        raise NoteNotFound() from None
    return attach_names([note])[0]
