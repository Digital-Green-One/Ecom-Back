"""Demo delivery zones and a pickup point for local development (idempotent, dev only), so a
fresh checkout shows a delivery quote. Existing rows (by name) are left untouched."""

import uuid

from apps.fulfillment import zones
from apps.fulfillment.models import PickupPoint, ShippingZone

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
