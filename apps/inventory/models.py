"""Models for the inventory module. Private to the module: no cross-module foreign keys.

Stock is an append-only `StockMovement` ledger plus a `StockLevel` projection per
(variant, store). Levels are only ever changed by `ledger` (and `reservations` for `reserved`)
while holding the row lock; the CHECK constraints are the database backstop.
"""

import uuid

from django.db import models
from django.db.models import F, Q

from apps.kernel.models import BaseModel, VersionedModel


class Store(VersionedModel):
    class Kind(models.TextChoices):
        WAREHOUSE = "warehouse", "Warehouse"
        SHOP = "shop", "Shop"

    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(max_length=12, unique=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    address = models.TextField(blank=True, default="")
    mobile = models.CharField(max_length=20, blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class MovementType(models.TextChoices):
    RECEIPT = "receipt", "Receipt"
    SALE = "sale", "Sale"
    RETURN = "return", "Return"
    ADJUSTMENT = "adjustment", "Adjustment"
    TRANSFER_OUT = "transfer_out", "Transfer out"
    TRANSFER_IN = "transfer_in", "Transfer in"


class StockMovement(models.Model):
    """One signed change of `on_hand`. Append-only (DB triggers forbid UPDATE/DELETE)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    variant_id = models.UUIDField()
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="movements")
    qty = models.IntegerField()
    type = models.CharField(max_length=16, choices=MovementType.choices)
    reference_type = models.CharField(max_length=30, blank=True, default="")
    reference_id = models.UUIDField(null=True, blank=True)
    actor_id = models.UUIDField(null=True, blank=True)
    reason = models.CharField(max_length=255, blank=True, default="")
    # Cost of a receipt (what one unit cost this time) and the variant's running average right
    # after it. Null = no cost given. Never edited: a correction is a new stock-in.
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    avg_cost_after = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=~Q(qty=0), name="movement_qty_nonzero")]
        indexes = [
            models.Index(fields=["store", "variant_id"], name="movement_store_variant_idx"),
            models.Index(fields=["reference_id"], name="movement_reference_idx"),
            models.Index(fields=["-created_at"], name="movement_created_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.type} {self.qty:+d} {self.variant_id}@{self.store_id}"


class VariantCost(BaseModel):
    """ONE running weighted-average cost per variant (all stores together). Changed only by
    `costing.apply_receipt`; the history lives on the movements (`unit_cost`, `avg_cost_after`)."""

    variant_id = models.UUIDField(unique=True)
    avg_cost = models.DecimalField(max_digits=12, decimal_places=2)
    qty_basis = models.IntegerField(default=0)  # units the average covered after the last receipt

    def __str__(self) -> str:
        return f"{self.variant_id}: {self.avg_cost}"


class StockLevel(VersionedModel):
    variant_id = models.UUIDField()
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="levels")
    on_hand = models.IntegerField(default=0)
    reserved = models.IntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["variant_id", "store"], name="uniq_level_variant_store"
            ),
            models.CheckConstraint(condition=Q(on_hand__gte=0), name="level_on_hand_gte_0"),
            models.CheckConstraint(condition=Q(reserved__gte=0), name="level_reserved_gte_0"),
            models.CheckConstraint(
                condition=Q(reserved__lte=F("on_hand")), name="level_reserved_lte_on_hand"
            ),
        ]

    @property
    def available(self) -> int:
        return self.on_hand - self.reserved

    def __str__(self) -> str:
        return f"{self.variant_id}@{self.store_id}: {self.on_hand}/{self.reserved}"


class Reservation(BaseModel):
    """Units held for an order: counted in `StockLevel.reserved`, not a movement."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMMITTED = "committed", "Committed"
        RELEASED = "released", "Released"
        EXPIRED = "expired", "Expired"

    order_ref = models.UUIDField()
    variant_id = models.UUIDField()
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="reservations")
    qty = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["order_ref", "variant_id", "store"], name="uniq_reservation_line"
            ),
            models.CheckConstraint(condition=Q(qty__gt=0), name="reservation_qty_gt_0"),
        ]
        indexes = [models.Index(fields=["status", "expires_at"], name="reservation_due_idx")]

    def __str__(self) -> str:
        return f"{self.order_ref} {self.variant_id}@{self.store_id} x{self.qty} [{self.status}]"


class StockTransfer(BaseModel):
    """Store-to-store move. Shipped-but-unreceived units are "in transit": in neither level."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        IN_TRANSIT = "in_transit", "In transit"
        RECEIVED = "received", "Received"
        CANCELLED = "cancelled", "Cancelled"
        CLOSED = "closed", "Closed"

    reference = models.CharField(max_length=20, unique=True)
    from_store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="transfers_out")
    to_store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="transfers_in")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    note = models.CharField(max_length=255, blank=True, default="")
    close_reason = models.CharField(max_length=255, blank=True, default="")
    created_by = models.UUIDField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(from_store=F("to_store")), name="transfer_distinct_stores"
            )
        ]

    def __str__(self) -> str:
        return f"{self.reference} [{self.status}]"


class StockTransferLine(BaseModel):
    transfer = models.ForeignKey(StockTransfer, on_delete=models.CASCADE, related_name="lines")
    variant_id = models.UUIDField()
    qty_requested = models.PositiveIntegerField()
    qty_shipped = models.PositiveIntegerField(default=0)
    qty_received = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["transfer", "variant_id"], name="uniq_transfer_line"),
            models.CheckConstraint(
                condition=Q(qty_requested__gt=0), name="transfer_line_requested_gt_0"
            ),
            models.CheckConstraint(
                condition=Q(qty_received__lte=F("qty_shipped")),
                name="transfer_line_received_lte_shipped",
            ),
        ]

    @property
    def in_transit(self) -> int:
        if self.transfer.status != StockTransfer.Status.IN_TRANSIT:
            return 0
        return self.qty_shipped - self.qty_received


class StockCount(BaseModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        FINALIZED = "finalized", "Finalized"
        CANCELLED = "cancelled", "Cancelled"

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="counts")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    created_by = models.UUIDField(null=True, blank=True)
    finalized_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"count {self.pk} @{self.store_id} [{self.status}]"


class StockCountLine(BaseModel):
    count = models.ForeignKey(StockCount, on_delete=models.CASCADE, related_name="lines")
    variant_id = models.UUIDField()
    expected = models.IntegerField()
    counted = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["count", "variant_id"], name="uniq_count_line")
        ]
