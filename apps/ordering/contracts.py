"""Public surface of the ordering module, for later slices (fulfillment, accounting, wallet).

They mostly consume the `order.*` outbox events; this is the synchronous lookup beside them.
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from apps.ordering import selectors


@dataclass(frozen=True)
class OrderInfo:
    order_id: uuid.UUID
    number: str
    user_id: uuid.UUID | None
    status: str
    payment_method: str
    payment_status: str
    grand_total: Decimal
    currency: str


def get_order_info(order_id: uuid.UUID) -> OrderInfo | None:
    order = selectors.order_by_id(order_id)
    if order is None:
        return None
    return OrderInfo(
        order.pk,
        order.number,
        order.user_id,
        order.status,
        order.payment_method,
        order.payment_status,
        order.grand_total,
        order.currency,
    )


def has_verified_purchase(user_id: uuid.UUID, product_id: uuid.UUID) -> bool:
    """True when the user has a delivered order containing the product."""
    return selectors.has_delivered_purchase(user_id, product_id) is not None
