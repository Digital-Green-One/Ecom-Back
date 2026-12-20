"""Order state machine and its stock/coupon side effects.

pending -> confirmed -> packed -> shipped -> delivered, cancelled (until shipped), returned
(from shipped or delivered). Stock: confirming commits the checkout reservation into sales;
cancelling a pending order releases it, cancelling or returning a confirmed one books the units
back (`restock_return`). The coupon use is given back whenever the order ends cancelled/returned.
The row lock plus a compare-and-set on `version` makes a transition happen exactly once.
"""

from collections import defaultdict

from django.db import transaction

from apps.audit import contracts as audit
from apps.inventory import contracts as inventory
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion
from apps.kernel.money import Money
from apps.kernel.outbox import publish_event
from apps.ordering.models import Order, OrderLine, OrderStatusEvent
from apps.promotions import contracts as promotions
from apps.wallet import contracts as wallet

TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"confirmed", "cancelled"}),
    "confirmed": frozenset({"packed", "cancelled"}),
    "packed": frozenset({"shipped", "cancelled"}),
    "shipped": frozenset({"delivered", "returned"}),
    "delivered": frozenset({"returned"}),
    "cancelled": frozenset(),
    "returned": frozenset(),
}
ALL = ("admin", "manager")
ROLES_FOR: dict[str, tuple[str, ...]] = {
    "confirmed": (*ALL, "support"),
    "packed": (*ALL, "warehouse"),
    "shipped": (*ALL, "warehouse"),
    "delivered": (*ALL, "warehouse"),
    "cancelled": (*ALL, "support"),
    "returned": (*ALL, "support"),
}


class InvalidTransition(ApiError):
    def __init__(self, current: str, target: str) -> None:
        super().__init__(
            "INVALID_ORDER_TRANSITION",
            409,
            f"An order cannot go from {current} to {target}.",
            {"from": current, "to": target, "allowed": sorted(TRANSITIONS.get(current, ()))},
        )


def _stock_effects(order: Order, current: str, target: str) -> None:
    if target == "confirmed":
        try:
            inventory.commit_reservation(order.pk)
        except ApiError as exc:
            if exc.code == "RESERVATION_NOT_ACTIVE":
                raise ApiError(
                    "RESERVATION_EXPIRED",
                    409,
                    "The stock hold expired; cancel this order and ask the customer to reorder.",
                ) from None
            raise
    elif target in ("cancelled", "returned"):
        if current == "pending":
            inventory.release_reservation(order.pk)
        else:
            by_store = defaultdict(list)
            for line in order.lines.all():
                by_store[line.store_id].append((line.variant_id, line.qty))
            for store_id, lines in by_store.items():
                inventory.restock_return(order.pk, lines, store_id)
        promotions.release(order.pk)


def _freeze_costs(order: Order) -> list[dict]:
    """On delivery: copy the variant's current cost onto each line still without one (an unknown
    cost stays null). Returns the lines as the delivered event carries them."""
    lines = list(order.lines.all())
    costs = inventory.cost_for_sale({line.variant_id for line in lines})
    changed = []
    for line in lines:
        if line.unit_cost is None and line.variant_id in costs:
            line.unit_cost = costs[line.variant_id]
            changed.append(line)
    if changed:
        OrderLine.objects.bulk_update(changed, ["unit_cost"])
    return [
        {"variant_id": line.variant_id, "qty": line.qty, "unit_cost": line.unit_cost}
        for line in lines
    ]


def _wallet_effects(order: Order, current: str, target: str) -> None:
    """Hold at checkout -> captured on confirm; released (pending) or refunded (later) on end."""
    if order.wallet_amount <= 0 or order.user_id is None:
        return
    ref = f"order:{order.pk}"
    if target == "confirmed":
        wallet.capture(ref)
    elif target in ("cancelled", "returned"):
        if current == "pending":
            wallet.release(ref)
        else:
            wallet.credit(
                order.user_id, Money.of(order.wallet_amount), "refund", ref, f"refund:{ref}"
            )


def confirm_paid(order_id, actor: Actor) -> Order:
    """Payment captured: mark the order paid and confirm it (idempotent for a paid order)."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_id)
        if order.payment_status == Order.PaymentStatus.PAID:
            return order
        order.payment_status = Order.PaymentStatus.PAID
        order.save_with_version(order.version)
        if order.status == "pending":
            return transition(order_id, "confirmed", actor, reason="paid online")
        return order  # already cancelled/expired: payments flags it for a refund


def transition(
    order_id,
    target: str,
    actor: Actor,
    *,
    expected_version: int | None = None,
    reason: str = "",
    only_from: tuple[str, ...] | None = None,
) -> Order:
    """Move an order to `target`. The caller has already checked who may do what; this checks
    the state machine, versions and effects. Raises `StaleVersion` for a stale `expected_version`.
    """
    with transaction.atomic():
        order = Order.objects.select_for_update().prefetch_related("lines").get(pk=order_id)
        if expected_version is not None and order.version != expected_version:
            raise StaleVersion(f"Order {order.pk} is at version {order.version}")
        current = order.status
        if only_from is not None and current not in only_from:
            raise InvalidTransition(current, target)
        if target not in TRANSITIONS.get(current, ()):
            raise InvalidTransition(current, target)
        if (
            target == "confirmed"
            and order.payment_method == "online"
            and order.payment_status != Order.PaymentStatus.PAID
        ):
            raise ApiError("ORDER_NOT_PAID", 409, "An online order is confirmed only once paid.")
        _stock_effects(order, current, target)
        _wallet_effects(order, current, target)
        order.status = target
        lines_cost = None
        if target == "delivered":
            order.payment_status = Order.PaymentStatus.PAID  # cash collected by the courier
            lines_cost = _freeze_costs(order)
        if target in ("cancelled", "returned") and reason:
            order.cancel_reason = reason[:255]
        order.save_with_version(order.version)
        OrderStatusEvent.objects.create(
            order=order,
            from_status=current,
            to_status=target,
            actor_id=actor.user_id,
            reason=reason,
        )
        audit.record(
            f"ordering.order.{target}",
            "order",
            str(order.pk),
            before={"status": current},
            after={"status": target, "reason": reason},
        )
        publish_event(
            f"order.{target}",
            1,
            "order",
            order.pk,
            {
                "order_id": order.pk,
                "number": order.number,
                "user_id": order.user_id,
                "from_status": current,
                "to_status": target,
                "grand_total": order.grand_total,
                "vat_total": order.vat_total,
                "payment_status": order.payment_status,
                **({"lines": lines_cost} if lines_cost is not None else {}),
            },
        )
    return order
