"""Fulfillment models. Orders are referenced by id only; the recipient and COD amount are copied
onto the shipment when it is booked so a courier consignment never changes after the fact.
"""

from django.db import models
from django.db.models import F, Q

from apps.kernel.models import BaseModel, VersionedModel


class Courier(models.TextChoices):
    STEADFAST = "steadfast", "Steadfast"
    PATHAO = "pathao", "Pathao"
    MANUAL = "manual", "Manual (staff)"


class ShipmentStatus(models.TextChoices):
    PENDING = "pending", "Pending booking"
    BOOKED = "booked", "Booked"
    IN_TRANSIT = "in_transit", "In transit"
    ON_HOLD = "on_hold", "On hold"
    DELIVERED = "delivered", "Delivered"
    RETURNED = "returned", "Returned"
    CANCELLED = "cancelled", "Cancelled"
    FAILED = "failed", "Booking failed"


# A shipment in one of these states no longer blocks a new shipment for the order.
INACTIVE = (ShipmentStatus.CANCELLED, ShipmentStatus.FAILED)


class Shipment(VersionedModel):
    order_id = models.UUIDField(db_index=True)
    order_number = models.CharField(max_length=24)
    user_id = models.UUIDField(null=True, blank=True)  # the customer (null = guest order)
    store_id = models.UUIDField(null=True, blank=True)  # first store of the order, for scoping
    courier = models.CharField(max_length=12, choices=Courier.choices)
    status = models.CharField(
        max_length=12, choices=ShipmentStatus.choices, default=ShipmentStatus.PENDING
    )
    consignment_id = models.CharField(max_length=64, blank=True, default="")
    tracking_code = models.CharField(max_length=64, blank=True, default="")
    recipient_name = models.CharField(max_length=120)
    recipient_phone = models.CharField(max_length=20)
    recipient_address = models.CharField(max_length=500)
    cod_amount = models.DecimalField(max_digits=12, decimal_places=2)
    cod_collected = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cod_remitted = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    failure_reason = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["order_id"],
                condition=~Q(status__in=["cancelled", "failed"]),
                name="uniq_active_shipment_per_order",
            ),
            models.UniqueConstraint(
                fields=["courier", "consignment_id"],
                condition=~Q(consignment_id=""),
                name="uniq_courier_consignment",
            ),
            models.CheckConstraint(
                condition=Q(cod_amount__gte=0, cod_collected__gte=0, cod_remitted__gte=0)
                & Q(cod_remitted__lte=F("cod_collected")),
                name="shipment_cod_sane",
            ),
        ]


class ShipmentEvent(BaseModel):
    """Append-only tracking history. `dedupe_key` makes courier webhooks idempotent."""

    shipment = models.ForeignKey(Shipment, on_delete=models.CASCADE, related_name="events")
    status = models.CharField(max_length=12)  # our status after mapping
    raw_status = models.CharField(max_length=64, blank=True, default="")  # the courier's word
    source = models.CharField(max_length=10)  # system | webhook | staff
    note = models.CharField(max_length=255, blank=True, default="")
    dedupe_key = models.CharField(max_length=128, null=True, blank=True, unique=True)

    class Meta:
        ordering = ["created_at", "id"]


class ShippingZone(VersionedModel):
    """A delivery zone: the districts it covers and what delivering there costs.

    The fee for a delivery is `standard_fee` (free at/above `free_over`), plus `per_kg_fee` for
    every started kg over `included_kg`, plus `urgent_surcharge` for the urgent method (null =
    urgent not offered here). A default zone catches every district no other zone lists.
    """

    name = models.CharField(max_length=100, unique=True)
    districts = models.JSONField(default=list, blank=True)  # district names, matched ignoring case
    is_default = models.BooleanField(default=False)
    standard_fee = models.DecimalField(max_digits=10, decimal_places=2)
    urgent_surcharge = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    free_over = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    per_kg_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    included_kg = models.DecimalField(max_digits=6, decimal_places=2, default=1)
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["is_default"],
                condition=Q(is_default=True, is_active=True),
                name="uniq_active_default_zone",
            ),
            models.CheckConstraint(
                condition=Q(standard_fee__gte=0, per_kg_fee__gte=0, included_kg__gte=0),
                name="zone_fees_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class PickupPoint(VersionedModel):
    """Where a customer can collect an order. `store_id` (when set) is the store whose stock is
    reserved first for pickup orders."""

    name = models.CharField(max_length=100, unique=True)
    address = models.CharField(max_length=300)
    phone = models.CharField(max_length=20, blank=True, default="")
    store_id = models.UUIDField(null=True, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self) -> str:
        return self.name
