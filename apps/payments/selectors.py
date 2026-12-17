"""Reads. Customers see only their own payments; staff roles see all."""

import uuid

from django.db.models import QuerySet

from apps.kernel.actor import Actor
from apps.payments.models import Payment

STAFF_ROLES = ("admin", "manager", "finance", "support")
REFUND_ROLES = ("admin", "finance")


def visible(actor: Actor) -> QuerySet[Payment]:
    qs = Payment.objects.prefetch_related("attempts", "events", "refunds")
    return qs if actor.has_role(*STAFF_ROLES) else qs.filter(user_id=actor.user_id)


def one(actor: Actor, payment_id: uuid.UUID) -> Payment | None:
    return visible(actor).filter(pk=payment_id).first()
