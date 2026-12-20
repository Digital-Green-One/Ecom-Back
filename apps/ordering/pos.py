"""Point of sale: a cashier sells directly from a store to a walk-in customer.

There is no cart and no delivery: the lines are priced server-side, the units come out of that
one store's stock immediately (reserve + commit in the same transaction), and the order is
recorded as paid and handed over (`delivered`). Run inside the caller's transaction
(`run_idempotent`); any failure, e.g. a stock shortage, rolls everything back.

Events: `order.delivered` (revenue recognition, same as any delivered order, with
`channel="pos"`) and `order.pos_paid` (cash/card received at the counter). Notifications and
accounting decide what to do with them; `order.placed` is not sent, nobody needs an "order
placed" email at the till.
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from django.utils import timezone

from apps.audit import contracts as audit
from apps.catalog import contracts as catalog
from apps.inventory import contracts as inventory
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import publish_event
from apps.ordering import checkout
from apps.ordering.models import Order, OrderLine, OrderStatusEvent
from apps.promotions import contracts as promotions

POS_ROLES = ("admin", "manager", "cashier")
HEAD_OFFICE_ROLES = ("admin", "manager")
MAX_LINES = 50
WALK_IN = "Walk-in customer"


@dataclass(frozen=True)
class PosRequest:
    store_id: uuid.UUID
    lines: tuple[tuple[uuid.UUID, int], ...]  # (variant id, qty)
    customer_name: str = ""
    phone: str = ""
    payment_method: str = "cash"
    coupon_code: str | None = None
    note: str = ""


def _may_sell_from(actor: Actor, store_id: uuid.UUID) -> bool:
    return actor.has_role(*HEAD_OFFICE_ROLES) or (
        actor.has_role("cashier") and store_id in actor.store_ids
    )


def place_pos_order(actor: Actor, request: PosRequest, now=None) -> Order:
    """Create a paid, handed-over order from `request.store_id`'s stock."""
    if not actor.has_role(*POS_ROLES):
        raise ApiError("FORBIDDEN", 403, "Staff only.")
    if not _may_sell_from(actor, request.store_id):
        raise ApiError("FORBIDDEN", 403, "You may not sell from this store.")
    if request.payment_method not in ("cash", "card"):
        raise ApiError("PAYMENT_METHOD_UNSUPPORTED", 400, "Unsupported payment method.")
    if request.store_id not in inventory.online_store_ids():
        raise ApiError("STORE_NOT_FOUND", 404, "Store not found.")

    wanted: dict[uuid.UUID, int] = defaultdict(int)  # a repeated variant adds up
    for variant_id, qty in request.lines:
        wanted[variant_id] += qty
    if not wanted or len(wanted) > MAX_LINES:
        raise ApiError("VALIDATION_ERROR", 400, f"Between 1 and {MAX_LINES} lines are required.")
    snaps = catalog.get_variants(wanted)
    prices = catalog.get_current_prices(wanted)
    unknown = [v for v in wanted if v not in snaps]
    if unknown:
        raise ApiError(
            "VARIANT_NOT_FOUND", 404, "Variant not found.", {"variants": [str(v) for v in unknown]}
        )
    bad = [
        {"variant_id": str(v), "issues": ["UNAVAILABLE" if not snaps[v].is_active else "NO_PRICE"]}
        for v in wanted
        if not snaps[v].is_active or snaps[v].product_status != "active" or v not in prices
    ]
    if bad:
        raise ApiError("ITEM_UNAVAILABLE", 409, "Some items can no longer be sold.", {"items": bad})

    priced = [
        promotions.PricingLine(v, snaps[v].product_id, prices[v], qty) for v, qty in wanted.items()
    ]
    breakdown = promotions.apply(priced, request.coupon_code, None)
    discounts = {d.variant_id: d.discount for d in breakdown.line_discounts}

    order_id, now = uuid.uuid4(), now or timezone.now()
    inventory.reserve(order_id, list(wanted.items()), [request.store_id], ttl=timedelta(minutes=5))
    inventory.commit_reservation(order_id)  # the goods leave the shop with the customer

    zero = Money.of("0")
    rows, vat_total = [], zero
    costs = inventory.cost_for_sale(wanted)  # frozen now: a POS sale is delivered on the spot
    for variant_id, qty in wanted.items():
        snap, price = snaps[variant_id], prices[variant_id]
        discount = discounts.get(variant_id, zero)
        line_total = Money.of(price.amount * qty) - discount
        vat = catalog.vat_component(line_total, snap.tax_percent)
        vat_total = vat_total + vat
        rows.append(
            OrderLine(
                order_id=order_id,
                variant_id=variant_id,
                product_id=snap.product_id,
                store_id=request.store_id,
                sku=snap.sku,
                product_name=snap.product_name,
                color=snap.color,
                size=snap.size,
                qty=qty,
                unit_price=price.amount,
                discount=discount.amount,
                line_total=line_total.amount,
                tax_percent=snap.tax_percent,
                vat_amount=vat.amount,
                unit_cost=costs.get(variant_id),
            )
        )
    order = Order(
        id=order_id,
        user_id=None,
        status="delivered",
        payment_method=request.payment_method,
        payment_status="paid",
        channel="pos",
        cashier_id=actor.user_id,
        delivery_method="in_store",
        customer_name=request.customer_name.strip() or WALK_IN,
        phone=request.phone.strip(),
        ship_line1="In-store sale",
        note=request.note,
        subtotal=breakdown.subtotal.amount,
        discount_total=breakdown.discount_total.amount,
        delivery_fee=zero.amount,
        vat_total=vat_total.amount,
        grand_total=breakdown.total.amount,
        coupon_code=next((a.code for a in breakdown.applied if a.code), ""),
    )
    checkout._save_with_unique_number(order, now)
    OrderLine.objects.bulk_create(rows)
    OrderStatusEvent.objects.create(
        order=order, to_status="delivered", actor_id=actor.user_id, reason="POS sale"
    )
    promotions.redeem(order_id, breakdown, None)
    audit.record(
        "ordering.order.pos_sale",
        "order",
        str(order.pk),
        after={
            "number": order.number,
            "store_id": str(request.store_id),
            "grand_total": order.grand_total,
            "payment_method": order.payment_method,
            "lines": len(rows),
        },
    )
    common = {
        "order_id": order.pk,
        "number": order.number,
        "user_id": None,
        "channel": "pos",
        "store_id": request.store_id,
        "currency": order.currency,
        "grand_total": order.grand_total,
        "vat_total": order.vat_total,
    }
    publish_event(
        "order.delivered",
        1,
        "order",
        order.pk,
        {
            **common,
            "from_status": "",
            "to_status": "delivered",
            "payment_status": "paid",
            "lines": [
                {"variant_id": r.variant_id, "qty": r.qty, "unit_cost": r.unit_cost} for r in rows
            ],
        },
    )
    publish_event(
        "order.pos_paid",
        1,
        "order",
        order.pk,
        {**common, "payment_method": order.payment_method, "amount": order.grand_total},
    )
    return order
