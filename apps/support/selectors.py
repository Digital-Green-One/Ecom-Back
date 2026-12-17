import uuid

from django.db.models import QuerySet

from apps.kernel.actor import Actor
from apps.support.models import Ticket

STAFF_ROLES = ("support", "admin", "manager")


def is_staff(actor: Actor) -> bool:
    return actor.has_role(*STAFF_ROLES)


def visible(actor: Actor) -> QuerySet[Ticket]:
    """Staff see every ticket; everyone else only their own."""
    qs = Ticket.objects.all()
    return qs if is_staff(actor) else qs.filter(user_id=actor.user_id)


def listing(actor: Actor, status: str | None = None, mine: bool = False, assigned_to=None):
    qs = visible(actor)
    if status:
        qs = qs.filter(status=status)
    if mine and is_staff(actor):
        qs = qs.filter(assigned_to=actor.user_id)
    if assigned_to is not None and is_staff(actor):
        qs = qs.filter(assigned_to=assigned_to)
    return qs


def get_ticket(actor: Actor, ticket_id: uuid.UUID) -> Ticket | None:
    return visible(actor).filter(pk=ticket_id).first()


def messages(actor: Actor, ticket: Ticket):
    qs = ticket.messages.all()
    return qs if is_staff(actor) else qs.filter(internal=False)
