"""Public surface of the ordering module, for later slices (fulfillment, accounting, wallet).

They mostly consume the `order.*` outbox events; this is the synchronous lookup beside them.
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from apps.kernel.actor import Actor
from apps.ordering import lifecycle, seeds, selectors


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


@dataclass(frozen=True)
class TrackingLine:
    product_id: uuid.UUID
    variant_id: uuid.UUID
    name: str
    qty: int
    unit_price: Decimal


@dataclass(frozen=True)
class TrackingOrder:
    """What ad-conversion tracking needs of an order; nothing else leaves the module."""

    order_id: uuid.UUID
    number: str
    payment_method: str
    payment_status: str
    grand_total: Decimal
    currency: str
    email: str
    phone: str
    lines: tuple[TrackingLine, ...]


def get_tracking_order(order_id: uuid.UUID) -> TrackingOrder | None:
    order = selectors.order_by_id(order_id)
    if order is None:
        return None
    return TrackingOrder(
        order.pk,
        order.number,
        order.payment_method,
        order.payment_status,
        order.grand_total,
        order.currency,
        order.email,
        order.phone,
        tuple(
            TrackingLine(x.product_id, x.variant_id, x.product_name, x.qty, x.unit_price)
            for x in order.lines.all()
        ),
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


# --- read-only aggregates for reporting (no personal data) -------------------------------------
_NOT_SALES = ("cancelled", "returned", "pending")


def sales_by_day(start, end) -> list[dict]:
    """Per UTC day: order count and gross revenue (grand_total) of orders that are not
    pending/cancelled/returned. `start`/`end` are inclusive dates."""
    from django.db.models import Count, Sum
    from django.db.models.functions import TruncDate

    from apps.ordering.models import Order

    rows = (
        Order.objects.filter(placed_at__date__gte=start, placed_at__date__lte=end)
        .exclude(status__in=_NOT_SALES)
        .annotate(day=TruncDate("placed_at"))
        .values("day")
        .annotate(orders=Count("id"), revenue=Sum("grand_total"))
        .order_by("day")
    )
    return [{"day": r["day"], "orders": r["orders"], "revenue": r["revenue"]} for r in rows]


def sales_by_product(start, end, limit: int = 20) -> list[dict]:
    from django.db.models import Sum

    from apps.ordering.models import OrderLine

    rows = (
        OrderLine.objects.filter(order__placed_at__date__gte=start, order__placed_at__date__lte=end)
        .exclude(order__status__in=_NOT_SALES)
        .values("product_id", "product_name")
        .annotate(qty=Sum("qty"), revenue=Sum("line_total"))
        .order_by("-revenue", "product_id")[:limit]
    )
    return [dict(r) for r in rows]


def orders_by_status(start, end) -> dict[str, int]:
    from django.db.models import Count

    from apps.ordering.models import Order

    rows = (
        Order.objects.filter(placed_at__date__gte=start, placed_at__date__lte=end)
        .values("status")
        .annotate(n=Count("id"))
    )
    return {r["status"]: r["n"] for r in rows}


def list_orders(status: str | None, start, end, limit: int = 20) -> list[dict]:
    """Newest first. No name, phone, email or address: only ids, status, money and dates."""
    from django.db.models import Count

    from apps.ordering.models import Order

    rows = Order.objects.filter(placed_at__date__gte=start, placed_at__date__lte=end)
    if status:
        rows = rows.filter(status=status)
    rows = rows.annotate(lines_count=Count("lines")).order_by("-placed_at", "-id")[
        : max(1, min(limit, 100))
    ]
    return [
        {
            "order_id": o.pk,
            "number": o.number,
            "status": o.status,
            "payment_method": o.payment_method,
            "payment_status": o.payment_status,
            "grand_total": o.grand_total,
            "lines": o.lines_count,
            "placed_at": o.placed_at.date(),
        }
        for o in rows
    ]


def sales_by_store(start, end) -> list[dict]:
    """Per store the stock was reserved from: distinct orders, units and line revenue of sales."""
    from django.db.models import Count, Sum

    from apps.ordering.models import OrderLine

    rows = (
        OrderLine.objects.filter(order__placed_at__date__gte=start, order__placed_at__date__lte=end)
        .exclude(order__status__in=_NOT_SALES)
        .values("store_id")
        .annotate(
            orders=Count("order_id", distinct=True), qty=Sum("qty"), revenue=Sum("line_total")
        )
        .order_by("-revenue", "store_id")
    )
    return [dict(r) for r in rows]


def returns_summary(start, end) -> list[dict]:
    """Per status in (returned, cancelled): orders and value placed in range, with the share of
    all orders placed in range (0..1)."""
    from django.db.models import Count, Sum

    from apps.ordering.models import Order

    in_range = Order.objects.filter(placed_at__date__gte=start, placed_at__date__lte=end)
    total = in_range.count()
    rows = (
        in_range.filter(status__in=("returned", "cancelled"))
        .values("status")
        .annotate(n=Count("id"), value=Sum("grand_total"))
        .order_by("status")
    )
    return [
        {"status": r["status"], "orders": r["n"], "value": r["value"], "total_orders": total}
        for r in rows
    ]


def top_customers(start, end, limit: int = 20) -> list[dict]:
    """Registered customers by revenue (guests excluded). Aggregates only: the user id is the
    sole identifier, no contact data."""
    from django.db.models import Count, Sum

    from apps.ordering.models import Order

    rows = (
        Order.objects.filter(
            placed_at__date__gte=start, placed_at__date__lte=end, user_id__isnull=False
        )
        .exclude(status__in=_NOT_SALES)
        .values("user_id")
        .annotate(orders=Count("id"), revenue=Sum("grand_total"))
        .order_by("-revenue", "user_id")[:limit]
    )
    return [dict(r) for r in rows]


def seed_ordering(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    """Dev-only demo orders in every state, POS sales, notes and reviews (idempotent)."""
    return seeds.seed_ordering(actors)


def seed_order_id(demo_number: int) -> uuid.UUID | None:
    """Dev-only: id of demo order `demo_number` (its customer note carries a `[demo-NN]` marker)."""
    from apps.ordering.models import Order

    marker = f"[demo-{demo_number:02d}]"
    return Order.objects.filter(note__contains=marker).values_list("pk", flat=True).first()


# --- sales with cost (delivered orders; revenue = line_total, profit over lines with known cost)
# Returned orders leave `delivered`, so a return simply drops out of these numbers.


def product_sales(product_id: uuid.UUID, start=None, end=None) -> dict:
    """`{"by_variant": {variant_id: {sold_qty, revenue, known_qty, known_revenue, known_cost}},
    "by_price": [{variant_id, unit_price, sold_qty}]}` for delivered orders placed in
    [start, end]."""
    return {
        "by_variant": selectors.sales_by_variant(product_id, start, end),
        "by_price": selectors.sales_by_price(product_id, start, end),
    }


def profit_by_product(start, end) -> list[dict]:
    """Per product: product_id, product_name, sold_qty, revenue, known_qty/revenue/cost."""
    return selectors.profit_by_product(start, end)
