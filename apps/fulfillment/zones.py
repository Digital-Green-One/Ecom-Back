"""Writes for shipping zones and pickup points (staff-managed reference data)."""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.audit import contracts as audit
from apps.fulfillment.models import PickupPoint, ShippingZone
from apps.kernel.errors import ApiError

ZONE_FIELDS = (
    "name",
    "districts",
    "is_default",
    "standard_fee",
    "urgent_surcharge",
    "free_over",
    "per_kg_fee",
    "included_kg",
    "sort_order",
    "is_active",
)
POINT_FIELDS = ("name", "address", "phone", "store_id", "sort_order", "is_active")


class ZoneNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("SHIPPING_ZONE_NOT_FOUND", 404, "Shipping zone not found.")


class PickupPointNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("PICKUP_POINT_NOT_FOUND", 404, "Pickup point not found.")


def _snapshot(row) -> dict:
    return {f.attname: getattr(row, f.attname) for f in row._meta.concrete_fields}


def _clean_districts(values) -> list[str]:
    seen, out = set(), []
    for raw in values or []:
        name = " ".join(str(raw).split())
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            out.append(name)
    return out


def _save(row, expected_version, what: str) -> None:
    try:
        row.full_clean(validate_unique=False, validate_constraints=False)
        with transaction.atomic():
            if expected_version is None:
                row.save()
            else:
                row.save_with_version(expected_version)
    except ValidationError as exc:
        raise ApiError(
            "VALIDATION_ERROR", 400, f"Invalid {what}.", {"errors": exc.message_dict}
        ) from None
    except IntegrityError:
        raise _conflict(row, what) from None


def _conflict(row, what: str) -> ApiError:
    model = type(row)
    if model.objects.exclude(pk=row.pk).filter(name=row.name).exists():
        return ApiError("NAME_TAKEN", 409, f"A {what} with this name already exists.")
    if getattr(row, "is_default", False):
        return ApiError("DEFAULT_ZONE_EXISTS", 409, "There is already an active default zone.")
    return ApiError("VALIDATION_ERROR", 400, f"The {what} violates a rule.")


def _apply(row, changes: dict, fields) -> None:
    for key, value in changes.items():
        if key in fields:
            setattr(row, key, _clean_districts(value) if key == "districts" else value)


def create_zone(changes: dict) -> ShippingZone:
    zone = ShippingZone()
    _apply(zone, changes, ZONE_FIELDS)
    _save(zone, None, "zone")
    audit.record("fulfillment.zone.created", "shipping_zone", str(zone.pk), after=_snapshot(zone))
    return zone


def update_zone(zone: ShippingZone, expected_version: int, changes: dict) -> ShippingZone:
    before = _snapshot(zone)
    _apply(zone, changes, ZONE_FIELDS)
    _save(zone, expected_version, "zone")
    audit.record(
        "fulfillment.zone.updated",
        "shipping_zone",
        str(zone.pk),
        before=before,
        after=_snapshot(zone),
    )
    return zone


def delete_zone(zone: ShippingZone) -> None:
    """Orders keep a copy of the zone name, so a zone can always be deleted."""
    audit.record("fulfillment.zone.deleted", "shipping_zone", str(zone.pk), before=_snapshot(zone))
    zone.delete()


def create_point(changes: dict) -> PickupPoint:
    point = PickupPoint()
    _apply(point, changes, POINT_FIELDS)
    _save(point, None, "pickup point")
    audit.record(
        "fulfillment.pickup.created", "pickup_point", str(point.pk), after=_snapshot(point)
    )
    return point


def update_point(point: PickupPoint, expected_version: int, changes: dict) -> PickupPoint:
    before = _snapshot(point)
    _apply(point, changes, POINT_FIELDS)
    _save(point, expected_version, "pickup point")
    audit.record(
        "fulfillment.pickup.updated",
        "pickup_point",
        str(point.pk),
        before=before,
        after=_snapshot(point),
    )
    return point


def delete_point(point: PickupPoint) -> None:
    audit.record(
        "fulfillment.pickup.deleted", "pickup_point", str(point.pk), before=_snapshot(point)
    )
    point.delete()
