# ruff: noqa: E501
"""Demo orders for local development (dev only; idempotent).

About 50 orders over ~60 days that tell realistic stories end to end, all through the real
services: checkout (stock reservation, price/VAT snapshot, coupon redemption, wallet hold), the
status machine (stock commit / restock, wallet capture / refund), online payments (fake gateway),
courier bookings with tracking histories (fake couriers), COD collection and remittance, POS
sales at the counter, refunds, staff notes and product reviews. Each step runs inside
`backdated(...)`, so orders, events, journals and notifications carry their story's dates.

Idempotency: every order's customer note ends in a marker `[demo-NN]`; an order whose marker
exists is skipped. Other modules are reached only through their `contracts`.
"""

import uuid
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.cart import contracts as cart
from apps.catalog import contracts as catalog
from apps.fulfillment import contracts as fulfillment
from apps.identity import contracts as identity
from apps.inventory import contracts as inventory
from apps.kernel.errors import ApiError
from apps.kernel.seeding import backdated, days_ago, rng
from apps.ordering import checkout, lifecycle, notes, pos, reviews
from apps.ordering.models import Order, Review
from apps.payments import contracts as payments

IMG = "https://picsum.photos/seed/{key}/800/800"

# (n, who, age in days, payment, final state, courier, options)
#  who: customer key, or "guest:<name>|<district>|<phone>"
#  payment: cod | sslcommerz | stripe | wallet | wallet+cod | wallet+<gateway>
ONLINE = (
    (
        1,
        "customer1",
        58,
        "cod",
        "delivered",
        "steadfast",
        {"coupon": "WELCOME10", "remit": "1", "review": 5},
    ),
    (2, "c01", 56, "sslcommerz", "delivered", "pathao", {"review": 4}),
    (
        3,
        "c02",
        54,
        "cod",
        "delivered",
        "manual",
        {"remit": "1", "note": "Customer prefers morning delivery"},
    ),
    (4, "c03", 52, "stripe", "delivered", "steadfast", {"band": "premium", "review": 5}),
    (
        5,
        "guest:Rina Das|Sylhet|01711200001",
        50,
        "cod",
        "delivered",
        "pathao",
        {
            "remit": "0.5",
            "note": "Guest order: confirm the address by phone before dispatch",
            "pin": True,
        },
    ),
    (6, "c05", 48, "wallet", "delivered", "steadfast", {"band": "cheap"}),
    (7, "c07", 46, "cod", "delivered", "pathao", {"fit": True, "review": 5, "remit": "1"}),
    (
        8,
        "customer2",
        44,
        "sslcommerz",
        "returned",
        "steadfast",
        {
            "refund": "gateway",
            "reason": "Size too small, customer asked to return",
            "note": "Customer reported the size runs small; return approved",
        },
    ),
    (
        9,
        "c09",
        42,
        "cod",
        "cancelled",
        "",
        {
            "cancel": "pending",
            "reason": "Customer changed their mind",
            "note": "Customer called to cancel",
        },
    ),
    (
        10,
        "c11",
        40,
        "wallet+cod",
        "delivered",
        "manual",
        {"wallet": "1500", "remit": "1", "band": "mid"},
    ),
    (
        11,
        "c01",
        38,
        "cod",
        "delivered",
        "steadfast",
        {"coupon": "EID25", "band": "mid", "lines": 2, "remit": "1", "review": 4},
    ),
    (12, "c02", 36, "stripe", "delivered", "pathao", {"fit": True, "review": 3}),
    (13, "c03", 34, "cod", "delivered", "steadfast", {"remit": "1"}),
    (14, "guest:Tanvir Ahmed|Dhaka|01711200002", 32, "cod", "delivered", "manual", {"remit": "1"}),
    (
        15,
        "customer1",
        30,
        "sslcommerz",
        "delivered",
        "pathao",
        {
            "band": "top",
            "lines": 1,
            "coupon": "SAVE500",
            "review": 5,
            "images": True,
            "note": "VIP customer, handle with care",
            "pin": True,
        },
    ),
    (
        16,
        "c05",
        28,
        "cod",
        "cancelled",
        "",
        {"cancel": "confirmed", "reason": "Duplicate order placed by mistake"},
    ),
    (17, "c07", 26, "sslcommerz", "delivered", "steadfast", {"refund": "partial", "review": 2}),
    (18, "c08", 24, "cod", "delivered", "pathao", {"remit": "0.5", "review": 4}),
    (
        19,
        "c09",
        22,
        "cod",
        "returned",
        "steadfast",
        {
            "courier_return": True,
            "reason": "Recipient refused the parcel",
            "note": "Courier says the parcel was refused at the door",
        },
    ),
    (20, "c11", 20, "sslcommerz", "failed", "", {}),
    (
        21,
        "customer2",
        19,
        "wallet+stripe",
        "delivered",
        "steadfast",
        {"wallet": "1000", "band": "mid"},
    ),
    (
        22,
        "c01",
        17,
        "cod",
        "delivered",
        "pathao",
        {"delivery": "urgent", "remit": "1", "review": 5, "images": True},
    ),
    (23, "c02", 15, "cod", "delivered", "", {"delivery": "pickup"}),
    (
        24,
        "c03",
        14,
        "sslcommerz",
        "delivered",
        "steadfast",
        {"coupon": "FIRST300", "band": "mid", "lines": 1},
    ),
    (25, "c05", 12, "cod", "delivered", "steadfast", {"fit": True, "remit": "1"}),
    (26, "c07", 11, "stripe", "shipped", "pathao", {}),
    (27, "c08", 10, "cod", "shipped", "steadfast", {}),
    (
        28,
        "customer1",
        9,
        "cod",
        "delivered",
        "pathao",
        {"coupon": "FIRST300", "band": "mid", "lines": 1, "review": 4},
    ),
    (29, "c09", 8, "sslcommerz", "packed", "", {}),
    (30, "c11", 7, "cod", "packed", "steadfast", {"book": True}),
    (31, "guest:Nasrin Akter|Rajshahi|01711200003", 6, "cod", "confirmed", "", {}),
    (32, "c01", 5, "stripe", "confirmed", "", {}),
    (33, "c02", 4, "cod", "confirmed", "", {}),
    (34, "c05", 3, "cod", "pending", "", {"coupon": "FIRST300", "band": "mid", "lines": 1}),
    (35, "c03", 3, "sslcommerz", "pending", "", {"payment": "pending"}),
    (36, "c07", 2, "stripe", "pending", "", {"payment": "flagged"}),
    (37, "customer2", 2, "cod", "pending", "", {}),
    (38, "c08", 1, "cod", "pending", "", {}),
    (39, "c09", 1, "sslcommerz", "cancelled", "", {"payment": "cancelled"}),
    (40, "customer1", 0, "cod", "confirmed", "", {"band": "mid"}),
    (41, "guest:Farhan Kabir|Chattogram|01711200004", 0, "cod", "pending", "", {}),
    (42, "c01", 21, "cod", "delivered", "steadfast", {"rebook": True, "remit": "1"}),
    (
        43,
        "c11",
        31,
        "wallet",
        "returned",
        "pathao",
        {"band": "cheap", "reason": "Colour not as expected"},
    ),
    (
        44,
        "c02",
        45,
        "sslcommerz",
        "cancelled",
        "",
        {
            "cancel": "confirmed",
            "refund": "gateway",
            "reason": "Customer asked to cancel before dispatch",
        },
    ),
)
# (n, store code, cashier key, age, payment, customer, phone, coupon)
POS_SALES = (
    (101, "DHK-SHOP", "cashier", 45, "cash", "", "", None),
    (102, "DHK-SHOP", "cashier", 33, "card", "Sadia Rahman", "01711300001", None),
    (103, "DHK-SHOP", "cashier", 21, "cash", "", "", None),
    (104, "DHK-SHOP", "cashier", 9, "card", "Mahbub Alam", "01711300002", None),
    (105, "CTG-SHOP", "cashier2", 29, "cash", "", "", None),
    (106, "CTG-SHOP", "cashier2", 13, "card", "Nargis Sultana", "01711300003", None),
    (107, "DHK-POP", "cashier3", 6, "cash", "", "", None),
)
CUSTOMER_NOTES = {
    "cod": ("Please call before delivery", "", "Leave with the guard if I am out", ""),
    "online": ("", "Gift: please include a card", ""),
}
REVIEW_TEXT = {
    5: ("Love it", "Beautiful fabric and the fit is perfect. Arrived earlier than promised."),
    4: (
        "Very nice",
        "Good quality for the price. The colour is slightly different from the photo.",
    ),
    3: (
        "It is okay",
        "Decent, but a little loose around the shoulders. Custom fit would have helped.",
    ),
    2: ("Late delivery", "The piece is fine but it took much longer than expected."),
}
STAFF_NOTE_BY_KEY = {"note": "support", "pin": "manager"}


def _staff(actors, key):
    return identity.get_actor(actors[key])


def _when(age: int, hours: float = 0.0):
    """Midday of `age` days ago plus `hours`, never in the future."""
    stamp = days_ago(age, hour=10) + timedelta(hours=hours)
    return min(stamp, timezone.now() - timedelta(minutes=2))


class _Catalogue:
    """Priced, sellable variants grouped by product, for deterministic picking."""

    def __init__(self) -> None:
        ids = catalog.sellable_variant_ids()
        snaps = catalog.get_variants(ids)
        prices = catalog.get_current_prices(ids)
        self.by_product: dict[uuid.UUID, list] = {}
        for vid in sorted(
            ids, key=lambda v: (snaps[v].product_name, snaps[v].color, snaps[v].size)
        ):
            if vid in prices:
                self.by_product.setdefault(snaps[vid].product_id, []).append(
                    (snaps[vid], prices[vid].amount)
                )
        self.products = sorted(self.by_product, key=lambda p: self.by_product[p][0][0].product_name)

    def pick(self, source, band: str, fit: bool, lines: int, exclude=()):
        low, high = {
            "cheap": (0, 2000),
            "mid": (1500, 4000),
            "premium": (4000, 99999),
            "top": (5000, 12000),
            "any": (0, 6500),
        }[band]
        pool = [
            p
            for p in self.products
            if low <= self.by_product[p][0][1] <= high
            and (not fit or self.by_product[p][0][0].allows_custom_fit)
            and p not in exclude
        ]
        chosen = source.sample(pool, min(lines, len(pool)))
        out = []
        for product in chosen:
            snap, _price = source.choice(self.by_product[product])
            out.append((snap.variant_id, 1 if band != "cheap" else source.choice((1, 2)), product))
        return out


def _contact(who: str, user_id, n: int) -> dict:
    if user_id is not None:
        contact = identity.default_contact(user_id)
    else:
        name, district, phone = who.removeprefix("guest:").split("|")
        slug = name.lower().replace(" ", ".")
        contact = {
            "customer_name": name, "phone": phone, "email": f"demo-guest.{slug}@example.test",
            "ship_line1": f"House {n}, Block C, {district} Sadar", "ship_line2": "",
            "ship_city": district, "ship_district": district, "ship_postal_code": "",
        }  # fmt: skip
    return contact


def _place_online(actors, catalogue, spec, pickup_id) -> Order | None:
    n, who, age, pay, _final, _courier, opts = spec
    source = rng(f"order-{n}")
    user_id = None if who.startswith("guest:") else actors[who]
    contact = _contact(who, user_id, n)
    fit = bool(opts.get("fit"))
    for attempt in range(6):  # a pick can fall short on stock; draw again
        lines = catalogue.pick(
            source, opts.get("band", "any"), fit, 1 if fit else source.choice((1, 2, 3))
        )
        profile = identity.measurement_profile_ids(user_id)[0] if fit else None
        method = "online" if pay in ("sslcommerz", "stripe") or "+s" in pay else "cod"
        wallet = None
        if pay.startswith("wallet"):
            wallet = Decimal(opts.get("wallet", "1000000"))
        natural = source.choice(CUSTOMER_NOTES["cod" if method == "cod" else "online"])
        contact["note"] = f"{natural} [demo-{n:02d}]".strip()
        when = _when(age)
        delivery = opts.get("delivery", "standard")
        try:
            with backdated(when):
                owner = cart.seed_fill_cart(user_id, [(v, q, profile) for v, q, _ in lines])
                with transaction.atomic():
                    return checkout.place_order(
                        owner,
                        checkout.CheckoutRequest(
                            contact=contact,
                            coupon_code=opts.get("coupon"),
                            payment_method=method,
                            use_wallet=wallet,
                            delivery_method=delivery,
                            pickup_point_id=pickup_id if delivery == "pickup" else None,
                        ),
                        now=when,
                    )
        except IntegrityError:
            # SQLite CHECKs compare floats: a discount split into odd cents can trip the order
            # arithmetic constraints. The transaction rolled back, so draw a different basket.
            if attempt == 5:
                raise
        except ApiError as exc:
            if attempt == 5:
                raise
            if exc.code == "COUPON_MIN_SUBTOTAL":
                opts = {**opts, "band": "top", "lines": 1}
            elif exc.code.startswith("COUPON_"):
                opts = {k: v for k, v in opts.items() if k != "coupon"}
            elif exc.code == "INSUFFICIENT_WALLET_BALANCE":
                opts = {**opts, "band": "cheap"}
            elif exc.code not in ("ITEM_UNAVAILABLE", "STOCK_UNAVAILABLE"):
                raise
    return None


def _transition(actor, order, target, age, hours, reason=""):
    with backdated(_when(age, hours)):
        lifecycle.transition(order.pk, target, actor, reason=reason)


def _drive(actors, spec, order) -> None:
    n, who, age, pay, final, courier, opts = spec
    user_id = None if who.startswith("guest:") else actors[who]
    manager, support = _staff(actors, "manager"), _staff(actors, "support")
    online = order.payment_method == "online"
    gateway = "stripe" if "stripe" in pay else "sslcommerz"
    hours = iter(range(1, 400, 5))

    # online orders: the gateway statement pays (and confirms) or fails (and cancels) the order
    state = opts.get("payment", "succeeded" if final not in ("pending", "failed") else None)
    if final == "failed":
        state = "failed"
    if online and state:
        with backdated(_when(age, 0.5)):
            payments.seed_pay_order(order.pk, user_id, gateway, state, order.phone)
        if state != "succeeded":
            return  # failed/cancelled: the order cancelled itself; pending/flagged: still unpaid
    if final == "pending":
        return
    if final == "cancelled":
        if opts.get("cancel") == "confirmed" and not online:
            _transition(manager, order, "confirmed", age, next(hours))
        if opts.get("refund") and online:
            with backdated(_when(age, 20)):
                payments.seed_refund_order(
                    actors["finance"],
                    order.pk,
                    opts["refund"],
                    None,
                    opts["reason"],
                    f"demo-refund-{n}",
                )
        _transition(support, order, "cancelled", age, 24, opts.get("reason", "Cancelled by staff"))
        return
    if not online:
        _transition(manager, order, "confirmed", age, next(hours))
    if final == "confirmed":
        return
    _transition(_staff(actors, "warehouse"), order, "packed", age, 26)
    if final == "packed":
        if opts.get("book"):  # booked with the courier, waiting for pickup
            with backdated(_when(age, 30)):
                fulfillment.seed_book_shipment(manager, order.pk, courier)
        return

    moved = max(age - 2, 0)
    if opts.get("delivery") == "pickup":  # collected in store: no courier
        _transition(manager, order, "shipped", moved, 2, "Ready for pickup")
        _transition(manager, order, "delivered", moved, 8, "Collected by the customer")
    else:
        if opts.get("rebook"):  # the courier refuses the booking; staff ship it themselves
            with backdated(_when(moved, 1)):
                try:
                    fulfillment.seed_book_shipment(manager, order.pk, "steadfast", fail=True)
                except ApiError:
                    pass
            courier = "manual"
        with backdated(_when(moved, 2)):
            fulfillment.seed_book_shipment(manager, order.pk, courier, tracking=f"DEMO-MAN-{n:04d}")
        path = (
            "transit"
            if final == "shipped"
            else "returned"
            if opts.get("courier_return")
            else "delivered"
        )
        if courier == "manual" and path == "delivered":
            path = "express"
        for step in range(1, fulfillment.seed_shipment_steps(path)):
            with backdated(_when(moved, 3 + step * 9)):
                fulfillment.seed_advance_shipment(manager, order.pk, path, step)
    if final == "shipped":
        return
    late = max(age - 9, 0)
    if final == "returned" and not opts.get("courier_return"):
        _transition(support, order, "returned", late, 3, opts.get("reason", "Customer return"))
        if opts.get("refund"):
            with backdated(_when(late, 6)):
                payments.seed_refund_order(
                    actors["finance"],
                    order.pk,
                    opts["refund"],
                    None,
                    opts.get("reason", "Return"),
                    f"demo-refund-{n}",
                )
    elif final == "delivered":
        if opts.get("remit"):
            with backdated(_when(late, 3)):
                fulfillment.seed_remit_cod(
                    order.pk, opts["remit"], "Weekly settlement from the courier"
                )
        if opts.get("refund") == "partial":
            with backdated(_when(late, 6)):
                payments.seed_refund_order(
                    actors["finance"],
                    order.pk,
                    "gateway",
                    "300",
                    "Goodwill refund for the delay",
                    f"demo-refund-{n}",
                )


def _add_notes(actors, spec, order) -> int:
    n, _who, age, _pay, _final, _courier, opts = spec
    if not opts.get("note"):
        return 0
    author = "manager" if opts.get("pin") else "support"
    with backdated(_when(age, 6)):
        notes.add_note(_staff(actors, author), order.pk, opts["note"], pinned=bool(opts.get("pin")))
    return 1


def _review(actors, spec, order) -> bool:
    n, who, age, _pay, _final, _courier, opts = spec
    rating = opts.get("review")
    if not rating or order.status != "delivered":
        return False
    line = order.lines.first()
    title, body = REVIEW_TEXT[rating]
    images = (
        [IMG.format(key=f"review-{n}-{i}") for i in range(1 + n % 3)] if opts.get("images") else []
    )
    try:
        with backdated(_when(max(age - 12, 0), 4)):
            reviews.create_review(actors[who], line.product_id, rating, title, body, images)
    except ApiError:
        return False
    return True


def _pos_sales(actors, catalogue) -> int:
    made = 0
    for n, code, cashier, age, method, customer, phone, coupon in POS_SALES:
        marker = f"[demo-{n}]"
        if Order.objects.filter(note__contains=marker).exists():
            continue
        store_id = inventory.store_ids_by_code([code])[code]
        source = rng(f"pos-{n}")
        stocked = {
            r["variant_id"]: r["on_hand"] - r["reserved"]
            for r in inventory.stock_by_store(
                [snap.variant_id for rows in catalogue.by_product.values() for snap, _ in rows],
                [store_id],
            )
        }
        pool = [
            (snap.variant_id, source.choice((1, 2)))
            for product in catalogue.products
            for snap, price in catalogue.by_product[product][:1]
            if stocked.get(snap.variant_id, 0) >= 4 and price < 5000
        ]
        lines = tuple(source.sample(pool, min(len(pool), source.choice((1, 2, 3)))))
        if not lines:
            continue
        with backdated(_when(age, 1.5)):
            with transaction.atomic():
                pos.place_pos_order(
                    _staff(actors, cashier),
                    pos.PosRequest(
                        store_id=store_id,
                        lines=lines,
                        customer_name=customer,
                        phone=phone,
                        payment_method=method,
                        coupon_code=coupon,
                        note=marker,
                    ),
                    now=_when(age, 1.5),
                )
        made += 1
    return made


def seed_ordering(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(("orders", "pos_orders", "notes", "reviews", "hidden_reviews"), 0)
    catalogue = _Catalogue()
    pickup = next((p.id for p in fulfillment.pickup_points() if "Flagship" in p.name), None)
    with payments.seed_gateways(), fulfillment.seed_couriers():
        for spec in ONLINE:
            n = spec[0]
            if Order.objects.filter(note__contains=f"[demo-{n:02d}]").exists():
                continue
            order = _place_online(actors, catalogue, spec, pickup)
            if order is None:
                continue
            _drive(actors, spec, order)
            order = Order.objects.get(pk=order.pk)
            made["orders"] += 1
            made["notes"] += _add_notes(actors, spec, order)
            made["reviews"] += _review(actors, spec, order)
        made["pos_orders"] = _pos_sales(actors, catalogue)

    # moderation: hide two reviews, and a staff note that held a wrong phone number
    manager = _staff(actors, "manager")
    already = Review.objects.filter(status="hidden").count()
    for review in Review.objects.filter(status="approved").order_by("rating", "created_at")[
        : max(0, 2 - already)
    ]:
        with backdated(days_ago(3)):
            reviews.moderate(actors["manager"], review.pk, "hidden")
        made["hidden_reviews"] += 1
    order = Order.objects.filter(note__contains="[demo-19]").first()
    if order is not None:
        found = [n for n, _ in notes.list_notes(manager, order.pk)]
        if found and found[0].hidden_at is None:
            with backdated(days_ago(15)):
                notes.hide_note(manager, order.pk, found[0].pk, "Contained a wrong phone number")
    return made
