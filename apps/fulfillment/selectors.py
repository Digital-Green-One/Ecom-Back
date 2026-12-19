"""Reads. Scope: admin/manager/finance/support see all; warehouse sees shipments of its stores;
customers see their own. Anything else is 404, never 403."""

from django.core.exceptions import ValidationError
from django.db.models import QuerySet

from apps.fulfillment.models import PickupPoint, Shipment, ShippingZone
from apps.fulfillment.zones import PickupPointNotFound, ZoneNotFound
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError

GLOBAL_READ_ROLES = ("admin", "manager", "finance", "support")
READ_ROLES = ("customer", "warehouse", *GLOBAL_READ_ROLES)


class ShipmentNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("SHIPMENT_NOT_FOUND", 404, "Shipment not found.")


def scoped(actor: Actor) -> QuerySet[Shipment]:
    queryset = Shipment.objects.prefetch_related("events")
    if actor.has_role(*GLOBAL_READ_ROLES):
        return queryset
    if actor.has_role("warehouse"):
        return queryset.filter(store_id__in=actor.store_ids)
    return queryset.filter(user_id=actor.user_id)


def list_shipments(actor: Actor, *, order_id=None, status: str | None = None) -> QuerySet[Shipment]:
    queryset = scoped(actor)
    if order_id:
        queryset = queryset.filter(order_id=order_id)
    if status:
        queryset = queryset.filter(status=status)
    return queryset


def get_shipment(actor: Actor, pk) -> Shipment:
    try:
        return scoped(actor).get(pk=pk)
    except (Shipment.DoesNotExist, ValueError, TypeError):
        raise ShipmentNotFound() from None


def list_zones() -> QuerySet[ShippingZone]:
    return ShippingZone.objects.all()


def get_zone(pk) -> ShippingZone:
    try:
        return ShippingZone.objects.get(pk=pk)
    except (ShippingZone.DoesNotExist, ValueError, TypeError, ValidationError):
        raise ZoneNotFound() from None


def list_points(*, active_only: bool = False) -> QuerySet[PickupPoint]:
    queryset = PickupPoint.objects.all()
    return queryset.filter(is_active=True) if active_only else queryset


def get_point(pk) -> PickupPoint:
    try:
        return PickupPoint.objects.get(pk=pk)
    except (PickupPoint.DoesNotExist, ValueError, TypeError, ValidationError):
        raise PickupPointNotFound() from None
