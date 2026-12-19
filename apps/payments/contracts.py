"""Public surface of payments for other modules (accounting later)."""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from apps.payments import services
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
