"""Reads. Customers see only their own wallet; staff read any wallet by user id."""

import uuid

from django.db.models import QuerySet

from apps.kernel.actor import Actor
from apps.wallet.models import LedgerEntry, TopUpRequest, Wallet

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


def entry(actor: Actor, entry_id: uuid.UUID) -> LedgerEntry | None:
    """One ledger entry: own for customers, any for staff (anyone else's is simply not found)."""
    qs = LedgerEntry.objects.select_related("wallet").filter(pk=entry_id)
    if not actor.has_role(*STAFF_ROLES):
        qs = qs.filter(wallet__user_id=actor.user_id)
    return qs.first()


def accounts(min_balance=None, has_held: bool = False, user_id: uuid.UUID | None = None):
    """Wallet balances, largest first (staff overview)."""
    qs = Wallet.objects.order_by("-balance", "id")
    if min_balance is not None:
        qs = qs.filter(balance__gte=min_balance)
    if has_held:
        qs = qs.filter(held__gt=0)
    if user_id is not None:
        qs = qs.filter(user_id=user_id)
    return qs


def topups(actor: Actor, status: str | None = None, user_id: uuid.UUID | None = None):
    """Own requests for customers; every request for staff (optionally for one user)."""
    qs = TopUpRequest.objects.all()
    if not actor.has_role(*STAFF_ROLES):
        qs = qs.filter(user_id=actor.user_id)
    elif user_id is not None:
        qs = qs.filter(user_id=user_id)
    return qs.filter(status=status) if status else qs


def topup(actor: Actor, request_id: uuid.UUID) -> TopUpRequest | None:
    return topups(actor).filter(pk=request_id).first()
