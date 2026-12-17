"""Ticket lifecycle. Workflow: open -> pending|resolved|closed, pending -> open|resolved|closed,
resolved -> open|closed, closed is final. A customer reply reopens a pending/resolved ticket; a
public staff reply moves an open ticket to pending (waiting for the customer)."""

import secrets

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.outbox import publish_event
from apps.ordering import contracts as ordering
from apps.support import selectors
from apps.support.models import Status, Ticket, TicketMessage

TRANSITIONS = {
    "open": {"pending", "resolved", "closed"},
    "pending": {"open", "resolved", "closed"},
    "resolved": {"open", "closed"},
    "closed": set(),
}


def _publish(kind: str, ticket: Ticket, **extra) -> None:
    publish_event(
        f"support.ticket.{kind}", 1, "ticket", ticket.pk,
        {"ticket_id": ticket.pk, "number": ticket.number, "user_id": ticket.user_id,
         "status": ticket.status, **extra},
    )  # fmt: skip


def open_ticket(actor: Actor, subject: str, body: str, priority: str, order_id=None) -> Ticket:
    if order_id is not None:
        info = ordering.get_order_info(order_id)
        if info is None or info.user_id != actor.user_id:
            raise ApiError("ORDER_NOT_FOUND", 404, "Order not found.")
    for _ in range(5):
        try:
            with transaction.atomic():
                ticket = Ticket.objects.create(
                    number="T" + secrets.token_hex(4).upper(), user_id=actor.user_id,
                    subject=subject, priority=priority, order_id=order_id,
                )  # fmt: skip
                break
        except IntegrityError:
            continue
    else:
        raise ApiError("TICKET_NUMBER_FAILED", 503, "Could not allocate a ticket number.")
    with transaction.atomic():
        TicketMessage.objects.create(ticket=ticket, author_id=actor.user_id, body=body)
        audit.record("support.ticket.opened", "ticket", str(ticket.pk), after={"subject": subject})
        _publish("opened", ticket)
    return ticket


def reply(actor: Actor, ticket_id, body: str, internal: bool = False) -> TicketMessage:
    staff = selectors.is_staff(actor)
    if internal and not staff:
        raise ApiError("FORBIDDEN", 403, "Only staff can add internal notes.")
    with transaction.atomic():
        ticket = Ticket.objects.select_for_update().filter(pk=ticket_id).first()
        if ticket is None or not (staff or ticket.user_id == actor.user_id):
            raise ApiError("TICKET_NOT_FOUND", 404, "Ticket not found.")
        if ticket.status == Status.CLOSED:
            raise ApiError("TICKET_CLOSED", 409, "This ticket is closed.")
        msg = TicketMessage.objects.create(
            ticket=ticket, author_id=actor.user_id, from_staff=staff, body=body, internal=internal
        )
        if not internal:
            if staff and ticket.status == Status.OPEN:
                ticket.status = Status.PENDING
            elif not staff and ticket.status in (Status.PENDING, Status.RESOLVED):
                ticket.status = Status.OPEN
            ticket.save_with_version(ticket.version)
            _publish("replied", ticket, from_staff=staff)
        else:
            Ticket.objects.filter(pk=ticket.pk).update(updated_at=timezone.now())
    return msg


def _change_status(ticket: Ticket, to: str) -> None:
    if to == ticket.status:
        return
    if to not in TRANSITIONS[ticket.status]:
        raise ApiError(
            "INVALID_TICKET_TRANSITION", 409, f"Cannot move a {ticket.status} ticket to {to}."
        )
    ticket.status = to
    ticket.closed_at = timezone.now() if to == Status.CLOSED else None


def staff_update(actor: Actor, ticket_id, version: int, changes: dict) -> Ticket:
    """Status / assignment / priority by staff; stale `version` raises StaleVersion (412)."""
    ticket = selectors.get_ticket(actor, ticket_id)
    if ticket is None or not selectors.is_staff(actor):
        raise ApiError("TICKET_NOT_FOUND", 404, "Ticket not found.")
    before = {"status": ticket.status, "assigned_to": str(ticket.assigned_to)}
    if "status" in changes:
        _change_status(ticket, changes["status"])
    for field in ("assigned_to", "priority"):
        if field in changes:
            setattr(ticket, field, changes[field])
    with transaction.atomic():
        ticket.save_with_version(version)
        audit.record(
            "support.ticket.updated", "ticket", str(ticket.pk), before=before,
            after={k: str(v) for k, v in changes.items()},
        )  # fmt: skip
        _publish("updated", ticket)
    return ticket


def close_own(actor: Actor, ticket_id) -> Ticket:
    with transaction.atomic():
        ticket = (
            Ticket.objects.select_for_update().filter(pk=ticket_id, user_id=actor.user_id).first()
        )
        if ticket is None:
            raise ApiError("TICKET_NOT_FOUND", 404, "Ticket not found.")
        _change_status(ticket, Status.CLOSED)
        ticket.save_with_version(ticket.version)
        audit.record("support.ticket.closed", "ticket", str(ticket.pk))
        _publish("closed", ticket)
    return ticket
