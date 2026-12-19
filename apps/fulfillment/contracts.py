"""Public surface of fulfillment for later slices (accounting reads COD cash, notifications read
tracking). Beyond these lookups consume the `shipment.*` outbox events."""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from apps.fulfillment import rates, seeds
from apps.fulfillment.models import Shipment
from apps.fulfillment.rates import DeliveryCharge, DeliveryQuote, MethodQuote, PickupInfo

__all__ = [
    "DeliveryCharge",
    "DeliveryQuote",
    "MethodQuote",
    "PickupInfo",
    "ShipmentInfo",
    "cod_aging",
    "cod_outstanding",
    "delivery_charge",
    "pickup_points",
    "quote_delivery",
    "seed_fulfillment",
    "shipment_for_order",
]


@dataclass(frozen=True)
class ShipmentInfo:
    shipment_id: uuid.UUID
    order_id: uuid.UUID
    courier: str
    status: str
    tracking_code: str
    cod_amount: Decimal
    cod_collected: Decimal
    cod_remitted: Decimal


def shipment_for_order(order_id: uuid.UUID) -> ShipmentInfo | None:
    row = (
        Shipment.objects.filter(order_id=order_id)
        .exclude(status__in=["cancelled", "failed"])
        .first()
    )
    if row is None:
        return None
    return ShipmentInfo(
        row.pk,
        row.order_id,
        row.courier,
        row.status,
        row.tracking_code,
        row.cod_amount,
        row.cod_collected,
        row.cod_remitted,
    )


def cod_outstanding() -> dict:
    """Cash collected by couriers but not yet remitted, and COD still to be collected."""
    from django.db.models import Count, Sum

    from apps.fulfillment.models import Shipment

    live = Shipment.objects.exclude(status__in=["cancelled", "failed"]).filter(cod_amount__gt=0)
    agg = live.aggregate(
        n=Count("id"),
        amount=Sum("cod_amount"),
        collected=Sum("cod_collected"),
        remitted=Sum("cod_remitted"),
    )
    zero = Decimal("0.00")
    amount, collected, remitted = (agg[k] or zero for k in ("amount", "collected", "remitted"))
    return {
        "shipments": agg["n"],
        "cod_total": amount,
        "collected": collected,
        "remitted": remitted,
        "awaiting_remittance": collected - remitted,
        "awaiting_collection": amount - collected,
    }


COD_AGE_BUCKETS = (
    ("0-7 days", 0, 7),
    ("8-14 days", 8, 14),
    ("15-30 days", 15, 30),
    ("31+ days", 31, None),
)


def cod_aging(today) -> list[dict]:
    """Live COD shipments (not cancelled/failed/returned) with cash still open, by shipment age in
    days at `today`: awaiting collection (cod - collected) and awaiting remittance (collected -
    remitted). A bucket is `{"bucket", "shipments", "awaiting_collection",
    "awaiting_remittance"}`."""
    from apps.fulfillment.models import Shipment

    zero = Decimal("0.00")
    out = [
        {"bucket": name, "shipments": 0, "awaiting_collection": zero, "awaiting_remittance": zero}
        for name, _lo, _hi in COD_AGE_BUCKETS
    ]
    live = Shipment.objects.exclude(status__in=["cancelled", "failed", "returned"]).filter(
        cod_amount__gt=0
    )
    for created, amount, collected, remitted in live.values_list(
        "created_at", "cod_amount", "cod_collected", "cod_remitted"
    ):
        open_collect, open_remit = amount - collected, collected - remitted
        if open_collect <= 0 and open_remit <= 0:
            continue
        age = max((today - created.date()).days, 0)
        for slot, (_name, lo, hi) in zip(out, COD_AGE_BUCKETS, strict=True):
            if age >= lo and (hi is None or age <= hi):
                slot["shipments"] += 1
                slot["awaiting_collection"] += max(open_collect, zero)
                slot["awaiting_remittance"] += max(open_remit, zero)
                break
    return out


def quote_delivery(
    district: str, subtotal: Decimal, weight_kg: Decimal = Decimal("0"), free_delivery: bool = False
) -> DeliveryQuote:
    """What each delivery method costs to `district` (zone fee, urgent surcharge, pickup)."""
    return rates.quote_delivery(district, subtotal, weight_kg, free_delivery)


def delivery_charge(
    district: str,
    method: str,
    subtotal: Decimal,
    weight_kg: Decimal = Decimal("0"),
    free_delivery: bool = False,
    pickup_point_id: uuid.UUID | None = None,
) -> DeliveryCharge:
    """The fee checkout charges for `method`; `ApiError` 400 when the method is not available."""
    return rates.delivery_charge(
        district, method, subtotal, weight_kg, free_delivery, pickup_point_id
    )


def pickup_points() -> list[PickupInfo]:
    return rates.pickup_points()


def seed_fulfillment(flagship_store_id: uuid.UUID | None = None) -> dict[str, int]:
    """Dev-only demo shipping zones and a pickup point (idempotent)."""
    return seeds.seed_fulfillment(flagship_store_id)


# --- dev-only demo helpers (the order seeder drives an order's delivery story) ----------------


def seed_fulfillment_demo(store_ids_by_code: dict[str, uuid.UUID]) -> dict[str, int]:
    """Dev-only extra shipping zones and pickup points (idempotent)."""
    return seeds.seed_fulfillment_demo(store_ids_by_code)


def seed_couriers():
    """Context manager: fake Steadfast/Pathao clients (no HTTP); yields them by name."""
    return seeds.demo_couriers()


def seed_book_shipment(actor, order_id: uuid.UUID, courier: str, tracking: str = "", fail=False):
    """Book a packed order with a courier (a manual shipment takes `tracking`)."""
    return seeds.book(actor, order_id, courier, tracking, fail)


def seed_shipment_steps(path: str) -> int:
    """How many statuses the demo tracking path has (the first one is the booking)."""
    return seeds.steps(path)


def seed_advance_shipment(actor, order_id: uuid.UUID, path: str, step: int):
    """Apply status `step` (1-based, after the booking) of a demo tracking path to the shipment."""
    return seeds.advance(actor, order_id, path, step)


def seed_remit_cod(order_id: uuid.UUID, fraction: str, note: str = "") -> None:
    """The courier remits `fraction` of the cash it collected for the order."""
    seeds.remit(order_id, fraction, note)
