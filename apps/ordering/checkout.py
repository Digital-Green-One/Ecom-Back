"""Checkout: cart -> order, all-or-nothing inside the caller's transaction (`run_idempotent`).

One transaction reserves stock (every line or none), snapshots prices, VAT and address, counts
the coupon use and empties the cart. Any failure - stock, coupon race, constraint - rolls the lot
back, including the reservation. Idempotency-Key replay is handled one level up.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.cart import contracts as cart
from apps.catalog import contracts as catalog
from apps.fulfillment import contracts as fulfillment
from apps.inventory import contracts as inventory
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import publish_event
from apps.ordering import numbering
from apps.ordering.models import Order, OrderLine, OrderStatusEvent
from apps.promotions import contracts as promotions
from apps.wallet import contracts as wallet

ADDRESS_FIELDS = (
    "customer_name",
    "phone",
    "email",
    "ship_line1",
    "ship_line2",
    "ship_city",
    "ship_district",
    "ship_postal_code",
    "note",
)


@dataclass(frozen=True)
class CheckoutRequest:
    contact: dict  # the ADDRESS_FIELDS
    coupon_code: str | None = None
    payment_method: str = "cod"
    use_wallet: Decimal | None = None  # wallet funds to pay with; the rest is cash on delivery
    delivery_method: str = "standard"  # standard | urgent | pickup
    pickup_point_id: uuid.UUID | None = None  # required for pickup


def _unavailable(lines) -> ApiError:
    return ApiError(
        "ITEM_UNAVAILABLE",
        409,
        "Some items in your cart can no longer be bought.",
        {"items": [{"variant_id": str(v), "issues": list(i)} for v, i in lines]},
    )


def place_order(owner: cart.CartOwner, request: CheckoutRequest, now=None) -> Order:
    """Create the order for the owner's cart. Call inside `transaction.atomic()`."""
    if request.payment_method not in ("cod", "online"):
        raise ApiError("PAYMENT_METHOD_UNSUPPORTED", 400, "Unsupported payment method.")
    snap = cart.checkout_snapshot(owner)
    if not snap.lines:
        raise ApiError("EMPTY_CART", 409, "The cart is empty.")
    # Stock shortages are reported exactly by `inventory.reserve` below; anything else (inactive
    # product, no price) is a cart the customer must fix first.
    bad = [
        (ln.variant_id, [i for i in ln.issues if i != "INSUFFICIENT_STOCK"])
        for ln in snap.lines
        if set(ln.issues) - {"INSUFFICIENT_STOCK"}
    ]
    if bad:
        raise _unavailable(bad)
    priced = [
        promotions.PricingLine(ln.variant_id, ln.product_id, ln.unit_price, ln.qty)
        for ln in snap.lines
    ]
    breakdown = promotions.apply(priced, request.coupon_code, owner.user_id)
    discounts = {d.variant_id: d.discount for d in breakdown.line_discounts}
    # The same function the public quote endpoint uses, so the quoted fee is the charged fee.
    charge = fulfillment.delivery_charge(
        request.contact.get("ship_district", ""),
        request.delivery_method,
        breakdown.total.amount,
        snap.weight_kg,
        breakdown.free_delivery,
        request.pickup_point_id,
    )
    fee = Money.of(charge.fee)
    contact = dict(request.contact)
    store_ids = inventory.online_store_ids()
    if charge.pickup is not None:  # snapshot where the customer collects, prefer that store's stock
        contact["ship_line1"] = f"Pickup: {charge.pickup.name}"
        contact["ship_line2"] = charge.pickup.address
        if charge.pickup.store_id in store_ids:
            store_ids = [
                charge.pickup.store_id,
                *(i for i in store_ids if i != charge.pickup.store_id),
            ]
    zero = Money.of("0")

    order_id = uuid.uuid4()
    now = now or timezone.now()
    reservations = inventory.reserve(
        order_id,
        [(ln.variant_id, ln.qty) for ln in snap.lines],
        store_ids,
        ttl=timedelta(hours=settings.ORDERING_RESERVATION_TTL_HOURS),
    )
    store_of = {r.variant_id: r.store_id for r in reservations}

    line_rows, vat_total = [], zero
    for ln in snap.lines:
        discount = discounts.get(ln.variant_id, zero)
        line_total = ln.line_total - discount
        vat = catalog.vat_component(line_total, ln.tax_percent)
        vat_total = vat_total + vat
        line_rows.append(
            OrderLine(
                order_id=order_id,
                variant_id=ln.variant_id,
                product_id=ln.product_id,
                store_id=store_of[ln.variant_id],
                sku=ln.sku,
                product_name=ln.product_name,
                color=ln.color,
                size=ln.size,
                qty=ln.qty,
                unit_price=ln.unit_price.amount,
                discount=discount.amount,
                line_total=line_total.amount,
                tax_percent=ln.tax_percent,
                vat_amount=vat.amount,
                custom_fit=ln.custom_fit,
                measurement_profile_id=ln.measurement_profile_id if ln.custom_fit else None,
                measurements=ln.measurement if ln.custom_fit else None,
            )
        )
    grand = breakdown.total + fee
    wallet_part = zero
    if request.use_wallet is not None and request.use_wallet > 0:
        if owner.user_id is None:
            raise ApiError("WALLET_LOGIN_REQUIRED", 401, "Sign in to pay with your wallet.")
        wallet_part = min(Money.of(request.use_wallet), grand)  # never more than the order
    coupon = next((a.code for a in breakdown.applied if a.code), "")
    order = Order(
        id=order_id,
        user_id=owner.user_id,
        subtotal=breakdown.subtotal.amount,
        discount_total=breakdown.discount_total.amount,
        delivery_fee=fee.amount,
        vat_total=vat_total.amount,
        grand_total=grand.amount,
        wallet_amount=wallet_part.amount,
        payment_method=request.payment_method,
        coupon_code=coupon,
        delivery_method=charge.method,
        delivery_zone=charge.zone,
        **{k: contact.get(k, "") for k in ADDRESS_FIELDS},
    )
    _save_with_unique_number(order, now)
    OrderLine.objects.bulk_create(line_rows)
    OrderStatusEvent.objects.create(order=order, to_status="pending", actor_id=owner.user_id)
    promotions.redeem(order_id, breakdown, owner.user_id)
    if wallet_part.amount > 0:  # funds stay held until the order is confirmed
        wallet.hold(owner.user_id, wallet_part, f"order:{order_id}")
    cart.clear_cart(snap.cart_id)

    audit.record(
        "ordering.order.placed",
        "order",
        str(order.pk),
        after={"number": order.number, "grand_total": order.grand_total, "lines": len(line_rows)},
    )
    publish_event(
        "order.placed",
        1,
        "order",
        order.pk,
        {
            "order_id": order.pk,
            "number": order.number,
            "user_id": order.user_id,
            "payment_method": order.payment_method,
            "currency": order.currency,
            "subtotal": order.subtotal,
            "discount_total": order.discount_total,
            "delivery_fee": order.delivery_fee,
            "delivery_method": order.delivery_method,
            "vat_total": order.vat_total,
            "grand_total": order.grand_total,
            "wallet_amount": order.wallet_amount,
            "coupon_code": order.coupon_code,
            "lines": [
                {
                    "variant_id": r.variant_id,
                    "product_id": r.product_id,
                    "qty": r.qty,
                    "unit_price": r.unit_price,
                    "line_total": r.line_total,
                }
                for r in line_rows
            ],
        },
    )
    return order


def _save_with_unique_number(order: Order, now) -> None:
    for _ in range(numbering.MAX_ATTEMPTS):
        order.number = numbering.new_number(now)
        try:
            with transaction.atomic():  # savepoint: a collision must not poison the checkout
                order.save(force_insert=True)
            return
        except IntegrityError:
            if not Order.objects.filter(number=order.number).exists():
                raise
    raise ApiError("ORDER_NUMBER_EXHAUSTED", 503, "Could not allocate an order number.")
