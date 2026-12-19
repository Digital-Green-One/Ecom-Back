"""Public surface of payments for other modules (accounting later)."""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from apps.payments import seeds, services
from apps.payments.models import Payment


@dataclass(frozen=True)
class PaymentInfo:
    payment_id: uuid.UUID
    status: str
    amount: Decimal
    refunded_amount: Decimal
    currency: str


def get_payment_info(order_id: uuid.UUID) -> PaymentInfo | None:
    p = Payment.objects.filter(order_id=order_id).first()
    return p and PaymentInfo(p.pk, p.status, p.amount, p.refunded_amount, p.currency)


def expire_stale() -> int:
    return services.expire_stale()


def payments_summary(start, end) -> list[dict]:
    """Per (gateway, status): count, amount and refunded amount for payments created in range."""
    from django.db.models import Count, Sum

    from apps.payments.models import Payment

    rows = (
        Payment.objects.filter(
            purpose="order", created_at__date__gte=start, created_at__date__lte=end
        )
        .values("gateway", "status")
        .annotate(n=Count("id"), amount=Sum("amount"), refunded=Sum("refunded_amount"))
        .order_by("gateway", "status")
    )
    return [dict(r) for r in rows]


# --- dev-only demo helpers (the order seeder drives an order's payment story) -----------------


def seed_gateways():
    """Context manager: fake SSLCommerz/Stripe adapters (nothing leaves the process)."""
    return seeds.demo_gateways()


def seed_pay_order(
    order_id: uuid.UUID,
    user_id: uuid.UUID | None,
    gateway: str,
    outcome: str,
    phone: str = "",
    txn: str = "",
) -> str:
    """Settle an online order's payment as succeeded/failed/cancelled/flagged/pending."""
    return seeds.pay_order(order_id, user_id, gateway, outcome, phone, txn)


def seed_topup_online(user_id: uuid.UUID, gateway: str, amount: str, outcome: str) -> str:
    """An online wallet top-up (succeeded credits the wallet, failed does not)."""
    return seeds.topup_online(user_id, gateway, amount, outcome)


def seed_refund_order(
    staff_id: uuid.UUID,
    order_id: uuid.UUID,
    method: str,
    amount: str | None,
    reason: str,
    key: str,
) -> None:
    """Refund a captured order payment to the gateway or the wallet (idempotent by key)."""
    seeds.refund_order(staff_id, order_id, method, amount, reason, key)
