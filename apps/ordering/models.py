"""Models for the ordering module. Every price, tax and address on an order is a snapshot taken at
checkout: later catalog or promotion edits never change a placed order. Variants, products and
stores are referenced by id only (no cross-module foreign keys).
"""

from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Length
from django.db.models.lookups import GreaterThanOrEqual, LessThanOrEqual

from apps.kernel.models import BaseModel, VersionedModel


class OrderStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    CONFIRMED = "confirmed", "Confirmed"
    PACKED = "packed", "Packed"
    SHIPPED = "shipped", "Shipped"
    DELIVERED = "delivered", "Delivered"
    CANCELLED = "cancelled", "Cancelled"
    RETURNED = "returned", "Returned"


class Order(VersionedModel):
    class PaymentMethod(models.TextChoices):
        COD = "cod", "Cash on delivery"
        ONLINE = "online", "Online payment"
        CASH = "cash", "Cash (in store)"
        CARD = "card", "Card (in store)"

    class Channel(models.TextChoices):
        ONLINE = "online", "Online"
        POS = "pos", "Point of sale"

    class DeliveryMethod(models.TextChoices):
        STANDARD = "standard", "Standard delivery"
        URGENT = "urgent", "Urgent delivery"
        PICKUP = "pickup", "Store pickup"
        IN_STORE = "in_store", "Handed over in store"

    class PaymentStatus(models.TextChoices):
        UNPAID = "unpaid", "Unpaid"
        PAID = "paid", "Paid"

    number = models.CharField(max_length=24, unique=True)
    user_id = models.UUIDField(null=True, blank=True)  # null = guest order
    status = models.CharField(
        max_length=12, choices=OrderStatus.choices, default=OrderStatus.PENDING
    )
    payment_method = models.CharField(
        max_length=8, choices=PaymentMethod.choices, default=PaymentMethod.COD
    )
    payment_status = models.CharField(
        max_length=8, choices=PaymentStatus.choices, default=PaymentStatus.UNPAID
    )
    currency = models.CharField(max_length=3, default="BDT")
    channel = models.CharField(max_length=8, choices=Channel.choices, default=Channel.ONLINE)
    cashier_id = models.UUIDField(null=True, blank=True)  # the staff member of a POS sale
    delivery_method = models.CharField(
        max_length=10, choices=DeliveryMethod.choices, default=DeliveryMethod.STANDARD
    )
    delivery_zone = models.CharField(max_length=100, blank=True, default="")  # name at checkout
    customer_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True, default="")
    ship_line1 = models.CharField(max_length=200)
    ship_line2 = models.CharField(max_length=200, blank=True, default="")
    ship_city = models.CharField(max_length=80)
    ship_district = models.CharField(max_length=80)
    ship_postal_code = models.CharField(max_length=12, blank=True, default="")
    note = models.CharField(max_length=500, blank=True, default="")
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    discount_total = models.DecimalField(max_digits=12, decimal_places=2)
    delivery_fee = models.DecimalField(max_digits=12, decimal_places=2)
    vat_total = models.DecimalField(max_digits=12, decimal_places=2)  # included in the prices
    grand_total = models.DecimalField(max_digits=12, decimal_places=2)
    wallet_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=0
    )  # paid by wallet
    coupon_code = models.CharField(max_length=40, blank=True, default="")
    cancel_reason = models.CharField(max_length=255, blank=True, default="")
    placed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-placed_at", "-id"]
        indexes = [
            models.Index(fields=["user_id", "-placed_at"], name="order_user_idx"),
            models.Index(fields=["status", "-placed_at"], name="order_status_idx"),
            models.Index(fields=["phone"], name="order_phone_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(payment_method__in=["cod", "online", "cash", "card"]),
                name="order_payment_method_valid",
            ),
            models.CheckConstraint(
                condition=Q(subtotal__gte=0, discount_total__gte=0, delivery_fee__gte=0)
                & Q(vat_total__gte=0)
                & Q(discount_total__lte=F("subtotal")),
                name="order_amounts_sane",
            ),
            models.CheckConstraint(
                condition=Q(grand_total=F("subtotal") - F("discount_total") + F("delivery_fee")),
                name="order_grand_total_adds_up",
            ),
            models.CheckConstraint(
                condition=Q(wallet_amount__gte=0, wallet_amount__lte=F("grand_total")),
                name="order_wallet_amount_sane",
            ),
        ]

    def __str__(self) -> str:
        return self.number


class OrderLine(BaseModel):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="lines")
    variant_id = models.UUIDField()
    product_id = models.UUIDField()
    store_id = models.UUIDField()  # where the stock was reserved
    sku = models.CharField(max_length=64)
    product_name = models.CharField(max_length=200)
    color = models.CharField(max_length=50, blank=True, default="")
    size = models.CharField(max_length=50, blank=True, default="")
    qty = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    discount = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2)  # after discount
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2)
    vat_amount = models.DecimalField(max_digits=12, decimal_places=2)
    # What one unit cost, frozen when the order is delivered (null = cost unknown). Later
    # stock-ins never change it.
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    # Custom fit (tailoring): the customer's measurements as they were when the order was placed.
    # A copy, never a live reference, so editing or deleting the saved profile later changes
    # nothing here; `measurement_profile_id` only remembers where it came from.
    custom_fit = models.BooleanField(default=False)
    measurement_profile_id = models.UUIDField(null=True, blank=True)
    measurements = models.JSONField(null=True, blank=True)  # {name, unit, values{}, notes}

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["product_id"], name="orderline_product_idx"),
            models.Index(fields=["variant_id"], name="orderline_variant_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(custom_fit=False) | Q(measurements__isnull=False),
                name="orderline_custom_fit_has_measurements",
            ),
            models.CheckConstraint(condition=Q(qty__gt=0), name="orderline_qty_gt_0"),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0, discount__gte=0, vat_amount__gte=0),
                name="orderline_amounts_gte_0",
            ),
            models.CheckConstraint(
                condition=Q(line_total=F("unit_price") * F("qty") - F("discount")),
                name="orderline_total_adds_up",
            ),
        ]


class OrderStatusEvent(BaseModel):
    """Append-only history of status changes."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="history")
    from_status = models.CharField(max_length=12, blank=True, default="")
    to_status = models.CharField(max_length=12)
    actor_id = models.UUIDField(null=True, blank=True)
    reason = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["created_at", "id"]


class ReviewStatus(models.TextChoices):
    PENDING = "pending", "Awaiting moderation"
    APPROVED = "approved", "Published"
    HIDDEN = "hidden", "Hidden by staff"


class Review(BaseModel):
    """A product review; only customers with a delivered order of the product may write one."""

    user_id = models.UUIDField()
    product_id = models.UUIDField()
    order_id = models.UUIDField()  # the delivered order that proves the purchase
    rating = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=120, blank=True, default="")
    body = models.TextField(blank=True, default="")
    images = models.JSONField(default=list, blank=True)  # up to 5 image URLs
    status = models.CharField(max_length=10, choices=ReviewStatus.choices, default="approved")
    moderated_by = models.UUIDField(null=True, blank=True)
    moderated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "product_id"], name="uniq_review_user_product"
            ),
            models.CheckConstraint(
                condition=Q(status__in=["pending", "approved", "hidden"]),
                name="review_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(rating__gte=1, rating__lte=5), name="review_rating_1_5"
            ),
        ]
        indexes = [
            models.Index(fields=["product_id", "-created_at"], name="review_product_idx"),
            models.Index(fields=["status", "-created_at"], name="review_status_idx"),
        ]


class OrderNote(BaseModel):
    """An internal staff note on an order. Append-only: the text is never edited. An admin or
    manager can hide a note (soft, with a reason); nothing is ever deleted. Customers never see
    notes."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="notes")
    author_id = models.UUIDField()
    body = models.CharField(max_length=2000)
    pinned = models.BooleanField(default=False)
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_by = models.UUIDField(null=True, blank=True)
    hidden_reason = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-pinned", "-created_at", "-id"]
        indexes = [models.Index(fields=["order", "-created_at"], name="ordernote_order_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(GreaterThanOrEqual(Length("body"), 1))
                & Q(LessThanOrEqual(Length("body"), 2000)),
                name="ordernote_body_1_2000",
            ),
            models.CheckConstraint(
                condition=Q(hidden_at__isnull=True) | Q(hidden_by__isnull=False),
                name="ordernote_hidden_has_actor",
            ),
        ]
