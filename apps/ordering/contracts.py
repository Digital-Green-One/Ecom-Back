"""Public surface of the ordering module, for later slices (fulfillment, accounting, wallet).

They mostly consume the `order.*` outbox events; this is the synchronous lookup beside them.
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from apps.kernel.actor import Actor
from apps.ordering import lifecycle, selectors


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
    customer_name: str = ""
    phone: str = ""
    address: str = ""
    store_ids: tuple[uuid.UUID, ...] = ()
    wallet_amount: Decimal = Decimal("0.00")
    email: str = ""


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
        order.customer_name,
        order.phone,
        ", ".join(
            p
            for p in (order.ship_line1, order.ship_line2, order.ship_city, order.ship_district)
            if p
        ),
        tuple(sorted({line.store_id for line in order.lines.all()}, key=str)),
        order.wallet_amount,
        order.email,
    )


def has_verified_purchase(user_id: uuid.UUID, product_id: uuid.UUID) -> bool:
    """True when the user has a delivered order containing the product."""
    return selectors.has_delivered_purchase(user_id, product_id) is not None


def transition_order(order_id: uuid.UUID, target: str, reason: str = "") -> None:
    """System-driven status change (courier events). Same state machine and side effects as the
    staff API; raises ApiError INVALID_ORDER_TRANSITION when the order cannot go there."""
    lifecycle.transition(
        order_id, target, Actor(None, frozenset({"system"}), frozenset()), reason=reason
    )


SYSTEM = Actor(None, frozenset({"system"}), frozenset())


def confirm_paid(order_id: uuid.UUID) -> str:
    """Online payment succeeded: mark paid and confirm. Returns the resulting order status."""
    return lifecycle.confirm_paid(order_id, SYSTEM).status


def cancel_unpaid(order_id: uuid.UUID, reason: str) -> None:
    """Online payment failed/cancelled/expired: cancel a still-pending unpaid order (releases
    stock, coupon and wallet hold). A no-op for any other state."""
    info = get_order_info(order_id)
    if info and info.status == "pending" and info.payment_status == "unpaid":
        lifecycle.transition(order_id, "cancelled", SYSTEM, reason=reason, only_from=("pending",))
