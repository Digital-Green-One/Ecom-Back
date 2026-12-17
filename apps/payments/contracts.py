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
