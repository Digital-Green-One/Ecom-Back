"""Demo delivery zones and a pickup point for local development (idempotent, dev only), so a
fresh checkout shows a delivery quote. Existing rows (by name) are left untouched."""

import uuid
from contextlib import contextmanager
from decimal import Decimal

from apps.fulfillment import couriers, services, zones
from apps.fulfillment.models import INACTIVE, PickupPoint, Shipment, ShippingZone

ZONES = (
    {
        "name": "Inside Dhaka",
        "districts": ["Dhaka"],
        "standard_fee": "60.00",
        "urgent_surcharge": "100.00",
        "free_over": "5000.00",
        "sort_order": 1,
    },
    {
        "name": "Outside Dhaka",
        "is_default": True,  # every district no other zone lists
        "standard_fee": "120.00",
        "urgent_surcharge": "200.00",
        "free_over": "10000.00",
        "sort_order": 2,
    },
)
POINT = {"name": "Dhaka Flagship pickup", "address": "Gulshan 1, Dhaka", "sort_order": 1}


def seed_fulfillment(flagship_store_id: uuid.UUID | None = None) -> dict[str, int]:
    made = {"zones": 0, "pickup_points": 0}
    for spec in ZONES:
        if not ShippingZone.objects.filter(name=spec["name"]).exists():
            zones.create_zone(spec)
            made["zones"] += 1
    if not PickupPoint.objects.filter(name=POINT["name"]).exists():
        zones.create_point({**POINT, "store_id": flagship_store_id})
        made["pickup_points"] += 1
    return made


# --- the richer demo set: more zones and pickup points, fake couriers, shipment stories -------

EXTRA_ZONES = (
    {
        "name": "Greater Dhaka",
        "districts": ["Gazipur", "Narayanganj", "Savar", "Tangail"],
        "standard_fee": "90.00",
        "urgent_surcharge": "150.00",
        "free_over": "7000.00",
        "per_kg_fee": "20.00",
        "sort_order": 3,
    },
    {
        "name": "Chattogram & Sylhet divisions",
        "districts": ["Chattogram", "Cox's Bazar", "Sylhet", "Cumilla"],
        "standard_fee": "130.00",
        "free_over": "9000.00",
        "per_kg_fee": "25.00",
        "sort_order": 4,
    },
)
EXTRA_POINTS = (
    {"name": "Chattogram Showroom pickup", "address": "Agrabad, Chattogram", "sort_order": 2},
    {"name": "Dhanmondi Pop-up pickup", "address": "Dhanmondi 27, Dhaka", "sort_order": 3},
)


def seed_fulfillment_demo(store_ids_by_code: dict[str, uuid.UUID]) -> dict[str, int]:
    made = {"zones": 0, "pickup_points": 0}
    for spec in EXTRA_ZONES:
        if not ShippingZone.objects.filter(name=spec["name"]).exists():
            zones.create_zone(spec)
            made["zones"] += 1
    for spec, code in zip(EXTRA_POINTS, ("CTG-SHOP", "DHK-POP"), strict=True):
        if not PickupPoint.objects.filter(name=spec["name"]).exists():
            zones.create_point({**spec, "store_id": store_ids_by_code.get(code)})
            made["pickup_points"] += 1
    return made


class DemoCourier:
    """Stands in for Steadfast / Pathao: consecutive fake consignment ids, never any HTTP."""

    def __init__(self, name: str, prefix: str) -> None:
        self.name, self.prefix, self.fail_next = name, prefix, False

    def create_consignment(self, request):
        from apps.fulfillment.couriers.base import Booking, CourierFailed

        if self.fail_next:
            self.fail_next = False
            raise CourierFailed(self.name, "Recipient address not serviceable.")
        n = Shipment.objects.filter(courier=self.name).count() + 1
        return Booking(f"{self.prefix}{100000 + n}", f"{self.prefix}TRK{880000 + n}")

    def webhook_authentic(self, headers) -> bool:
        return False

    def parse_webhook(self, body):
        return None


@contextmanager
def demo_couriers():
    clients = {"steadfast": DemoCourier("steadfast", "SF"), "pathao": DemoCourier("pathao", "PT")}
    for name, client in clients.items():
        couriers.override(name, client)
    try:
        yield clients
    finally:
        for name in clients:
            couriers.override(name, None)


# status path -> [(status, raw courier word, note)]
PATHS = {
    "delivered": [
        ("booked", "", ""),
        ("in_transit", "picked_up", "Picked up from the shop"),
        ("on_hold", "recipient_unavailable", "Recipient not reachable, retry tomorrow"),
        ("in_transit", "out_for_delivery", "Out for delivery"),
        ("delivered", "delivered", "Delivered to recipient"),
    ],
    "express": [
        ("booked", "", ""),
        ("in_transit", "picked_up", "Picked up"),
        ("delivered", "delivered", "Delivered"),
    ],
    "transit": [("booked", "", ""), ("in_transit", "at_hub", "Arrived at the sorting hub")],
    "booked": [("booked", "", "")],
    "returned": [
        ("booked", "", ""),
        ("in_transit", "picked_up", "Picked up"),
        ("returned", "cancelled", "Recipient refused the parcel"),
    ],
}


def book(actor, order_id, courier: str, tracking: str = "", fail: bool = False):
    """Book the order with `courier` (a manual one takes the tracking code from `tracking`)."""
    if fail:
        couriers.get_courier(courier).fail_next = True
    return services.create_shipment(actor, order_id, courier, tracking_code=tracking)


def steps(path: str) -> int:
    """Number of statuses in the demo tracking path (the first is the booking)."""
    return len(PATHS[path])


def advance(actor, order_id, path: str, step: int):
    """Apply status number `step` (1-based after the booking) of PATHS[path] to the shipment."""
    shipment = Shipment.objects.filter(order_id=order_id).exclude(status__in=INACTIVE).first()
    status, raw, note = PATHS[path][step]
    if shipment.courier == "manual":
        shipment = services.staff_update_status(actor, shipment, status, note)
    else:
        shipment, _ = services.apply_status(
            shipment.pk, status, raw=raw, source="webhook", note=note
        )
    return Shipment.objects.get(pk=shipment.pk)


def remit(order_id, fraction: str, note: str = "") -> None:
    """The courier pays out `fraction` (e.g. "1", "0.5") of the COD cash it collected."""
    shipment = Shipment.objects.filter(order_id=order_id).exclude(status__in=INACTIVE).first()
    amount = (shipment.cod_collected * Decimal(fraction)).quantize(Decimal("0.01"))
    amount -= shipment.cod_remitted
    if amount > 0:
        services.record_remittance(shipment.pk, amount, note)
