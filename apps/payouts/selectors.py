"""Reads. Staff (admin, finance, manager) see batches; customers see only their own withdrawals
(someone else's is a 404, never a 403, so ids cannot be probed)."""

import uuid
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from apps.kernel.actor import Actor
from apps.payouts.models import (
    ExchangeRate,
    PayoutBatch,
    PayoutItem,
    PayoutStatusHistory,
    WithdrawalRequest,
)

STAFF_ROLES = ("admin", "finance", "manager")


def list_batches(status: str | None = None) -> QuerySet[PayoutBatch]:
    qs = PayoutBatch.objects.all()
    return qs.filter(status=status) if status else qs


def get_batch(batch_id: uuid.UUID) -> PayoutBatch | None:
    return PayoutBatch.objects.filter(pk=batch_id).first()


def batch_items(batch: PayoutBatch) -> list[PayoutItem]:
    return list(PayoutItem.objects.filter(batch=batch).order_by("line_no"))


def batch_history(batch: PayoutBatch) -> list[PayoutStatusHistory]:
    return list(PayoutStatusHistory.objects.filter(batch=batch))


def item_counts(batch: PayoutBatch) -> dict[str, int]:
    agg = PayoutItem.objects.filter(batch=batch).aggregate(
        pending=Count("pk", filter=Q(status="pending")),
        paid=Count("pk", filter=Q(status="paid")),
        failed=Count("pk", filter=Q(status="failed")),
        cancelled=Count("pk", filter=Q(status="cancelled")),
    )
    return agg


def list_own_withdrawals(
    user_id: uuid.UUID, status: str | None = None
) -> QuerySet[WithdrawalRequest]:
    qs = WithdrawalRequest.objects.filter(user_id=user_id)
    return qs.filter(status=status) if status else qs


def list_withdrawals(
    actor: Actor, status: str | None = None, user_id: uuid.UUID | None = None
) -> QuerySet[WithdrawalRequest]:
    """Customers: their own. Staff: everyone's (optionally one user's)."""
    qs = WithdrawalRequest.objects.all()
    if actor.has_role(*STAFF_ROLES):
        if user_id:
            qs = qs.filter(user_id=user_id)
    else:
        qs = qs.filter(user_id=actor.user_id)
    return qs.filter(status=status) if status else qs


def get_withdrawal(actor: Actor, withdrawal_id: uuid.UUID) -> WithdrawalRequest | None:
    wd = WithdrawalRequest.objects.filter(pk=withdrawal_id).first()
    if wd is None or not (actor.has_role(*STAFF_ROLES) or wd.user_id == actor.user_id):
        return None
    return wd


def withdrawal_history(wd: WithdrawalRequest) -> list[PayoutStatusHistory]:
    return list(PayoutStatusHistory.objects.filter(withdrawal=wd))


def current_rates(at: datetime | None = None) -> list[ExchangeRate]:
    """The rate in force per currency at `at` (now): latest effective_from not in the future."""
    at = at or timezone.now()
    latest: dict[str, ExchangeRate] = {}
    for row in ExchangeRate.objects.filter(effective_from__lte=at).order_by(
        "-effective_from", "-created_at"
    ):
        latest.setdefault(row.currency, row)
    return sorted(latest.values(), key=lambda r: r.currency)


def rate_history(currency: str) -> QuerySet[ExchangeRate]:
    return ExchangeRate.objects.filter(currency=currency.upper())


def convert(amount: Decimal, currency: str, at: datetime | None = None) -> dict | None:
    """BDT `amount` shown in `currency` (display only), or None when no rate is known."""
    row = next((r for r in current_rates(at) if r.currency == currency.upper()), None)
    if row is None:
        return None
    value = (amount / row.rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "currency": row.currency,
        "amount": value,
        "rate": row.rate,
        "effective_from": row.effective_from,
    }
