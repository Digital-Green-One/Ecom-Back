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
