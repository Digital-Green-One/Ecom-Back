"""Delivery quotes: which zone a district belongs to and what each delivery method costs.

Pure reads, no dependency on ordering: checkout and the public quote endpoint call the same
function, so the quoted fee is the fee charged. Without a matching zone (none configured, or no
default zone) the flat `ORDERING_DELIVERY_FEE` applies, free from the
`ORDERING_FREE_DELIVERY_THRESHOLD` order total.
"""

import math
import uuid
from dataclasses import dataclass
from decimal import Decimal

from django.conf import settings

from apps.fulfillment.models import PickupPoint, ShippingZone
from apps.kernel.errors import ApiError

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
STANDARD, URGENT, PICKUP = "standard", "urgent", "pickup"
METHODS = (STANDARD, URGENT, PICKUP)


@dataclass(frozen=True)
class MethodQuote:
    method: str
    available: bool
    fee: Decimal
    free: bool = False  # the delivery charge is waived (promotion or free-over threshold)


@dataclass(frozen=True)
class PickupInfo:
    id: uuid.UUID
    name: str
    address: str
    phone: str
    store_id: uuid.UUID | None


@dataclass(frozen=True)
class DeliveryQuote:
    zone_id: uuid.UUID | None  # None: the flat fallback applied
    zone: str
    options: tuple[MethodQuote, ...]

    def option(self, method: str) -> MethodQuote | None:
        return next((o for o in self.options if o.method == method), None)


def _money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT)


def _norm(name: str) -> str:
    return " ".join(str(name).split()).casefold()


def zone_for(district: str) -> ShippingZone | None:
    """The active zone listing the district (case-insensitive), else the active default zone."""
    wanted = _norm(district)
    zones = list(ShippingZone.objects.filter(is_active=True))
    for zone in zones:
        if wanted and wanted in {_norm(d) for d in zone.districts}:
            return zone
    return next((z for z in zones if z.is_default), None)


def pickup_points() -> list[PickupInfo]:
    return [
        PickupInfo(p.pk, p.name, p.address, p.phone, p.store_id)
        for p in PickupPoint.objects.filter(is_active=True)
    ]


def _flat_threshold() -> Decimal:
    return Decimal(str(settings.ORDERING_FREE_DELIVERY_THRESHOLD))


def quote_delivery(
    district: str,
    subtotal: Decimal,
    weight_kg: Decimal = ZERO,
    free_delivery: bool = False,
) -> DeliveryQuote:
    """Every method's fee for a delivery to `district`. `subtotal` is the order total after
    discounts and before delivery; `free_delivery` comes from a free-delivery promotion."""
    subtotal, weight = Decimal(str(subtotal)), Decimal(str(weight_kg))
    zone = zone_for(district)
    threshold = _flat_threshold()
    free = free_delivery or (threshold > 0 and subtotal >= threshold)
    if zone is None:
        standard = ZERO if free else _money(settings.ORDERING_DELIVERY_FEE)
        options = [MethodQuote(STANDARD, True, standard, free), MethodQuote(URGENT, False, ZERO)]
        name = ""
    else:
        free = free or (zone.free_over is not None and subtotal >= zone.free_over)
        extra_kg = max(Decimal(0), weight - zone.included_kg)
        per_kg = zone.per_kg_fee * math.ceil(extra_kg)
        standard = ZERO if free else _money(zone.standard_fee + per_kg)
        urgent_on = zone.urgent_surcharge is not None
        urgent = _money(standard + (zone.urgent_surcharge or 0))
        options = [
            MethodQuote(STANDARD, True, standard, free),
            MethodQuote(URGENT, urgent_on, urgent if urgent_on else ZERO, free and urgent_on),
        ]
        name = zone.name
    options.append(MethodQuote(PICKUP, PickupPoint.objects.filter(is_active=True).exists(), ZERO))
    return DeliveryQuote(zone.pk if zone else None, name, tuple(options))


@dataclass(frozen=True)
class DeliveryCharge:
    method: str
    fee: Decimal
    zone: str
    pickup: PickupInfo | None = None


def delivery_charge(
    district: str,
    method: str,
    subtotal: Decimal,
    weight_kg: Decimal = ZERO,
    free_delivery: bool = False,
    pickup_point_id: uuid.UUID | None = None,
) -> DeliveryCharge:
    """The fee checkout charges. Raises 400 for a method the zone does not offer, and for a
    pickup without a valid, active pickup point."""
    if method not in METHODS:
        raise ApiError("DELIVERY_METHOD_UNAVAILABLE", 400, "Unknown delivery method.")
    if method == PICKUP:
        point = next((p for p in pickup_points() if p.id == pickup_point_id), None)
        if pickup_point_id is None or point is None:
            raise ApiError("PICKUP_POINT_INVALID", 400, "Choose an available pickup point.")
        return DeliveryCharge(PICKUP, ZERO, "", point)
    quote = quote_delivery(district, subtotal, weight_kg, free_delivery)
    chosen = quote.option(method)
    if chosen is None or not chosen.available:
        raise ApiError(
            "DELIVERY_METHOD_UNAVAILABLE",
            400,
            f"{method.capitalize()} delivery is not available here.",
        )
    return DeliveryCharge(method, chosen.fee, quote.zone)
