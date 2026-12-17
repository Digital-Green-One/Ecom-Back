"""Reads. Customers see only their own wallet; staff read any wallet by user id."""

import uuid

from django.db.models import QuerySet

from apps.kernel.actor import Actor
from apps.wallet.models import LedgerEntry, Wallet

STAFF_ROLES = ("admin", "manager", "finance", "support")


def wallet_for(user_id: uuid.UUID) -> Wallet | None:
    return Wallet.objects.filter(user_id=user_id).first()


def target_user(actor: Actor, user_id: uuid.UUID | None) -> uuid.UUID:
    """Customers are pinned to themselves; staff may name a user."""
    if user_id is not None and user_id != actor.user_id and actor.has_role(*STAFF_ROLES):
        return user_id
    return actor.user_id


def statement(user_id: uuid.UUID) -> QuerySet[LedgerEntry]:
    return LedgerEntry.objects.filter(wallet__user_id=user_id)
