"""Payments models. A `Payment` is the one payment record of an order; each trip to a gateway is a
`PaymentAttempt` with its own unique reference (our `tran_id`). `PaymentEvent` is the append-only
status history (DB triggers forbid UPDATE/DELETE); `GatewayEvent` makes webhooks idempotent.
The DB allows only one succeeded attempt per payment and one payment per order.
"""

from django.db import models
from django.db.models import F, Q

from apps.kernel.models import BaseModel, VersionedModel


class Gateway(models.TextChoices):
    SSLCOMMERZ = "sslcommerz", "SSLCommerz"
    STRIPE = "stripe", "Stripe"


class PaymentStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"
    EXPIRED = "expired", "Expired"
    FLAGGED = "flagged", "Flagged for review"


class Purpose(models.TextChoices):
    ORDER = "order", "Order payment"
    WALLET_TOPUP = "wallet_topup", "Wallet top-up"


class Payment(VersionedModel):
    # Order payments have an order; a wallet top-up has none (and credits the wallet instead).
    order_id = models.UUIDField(unique=True, null=True, blank=True)
    purpose = models.CharField(max_length=12, choices=Purpose.choices, default=Purpose.ORDER)
    order_number = models.CharField(max_length=24)  # a top-up gets a TU... number
    user_id = models.UUIDField(null=True, blank=True)  # null = guest order
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default="BDT")
    status = models.CharField(
        max_length=10, choices=PaymentStatus.choices, default=PaymentStatus.PENDING
    )
    gateway = models.CharField(max_length=12, choices=Gateway.choices, blank=True, default="")
    captured_at = models.DateTimeField(null=True, blank=True)
    refunded_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user_id", "-created_at"], name="payment_user_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive"),
            models.CheckConstraint(
                condition=Q(refunded_amount__gte=0, refunded_amount__lte=F("amount")),
                name="payment_refund_sane",
            ),
        ]


class AttemptStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"
    EXPIRED = "expired", "Expired"
    FLAGGED = "flagged", "Flagged"  # amount/currency mismatch or duplicate capture: never confirmed


class PaymentAttempt(BaseModel):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="attempts")
    gateway = models.CharField(max_length=12, choices=Gateway.choices)
    reference = models.CharField(max_length=40, unique=True)  # sent to the gateway as tran_id
    gateway_ref = models.CharField(max_length=128, blank=True, default="")  # session id
    gateway_txn_id = models.CharField(max_length=128, blank=True, default="")  # intent / bank tran
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    status = models.CharField(
        max_length=10, choices=AttemptStatus.choices, default=AttemptStatus.PENDING
    )
    redirect_url = models.TextField(blank=True, default="")
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["payment"],
                condition=Q(status="succeeded"),
                name="payment_one_success_per_payment",
            )
        ]


class PaymentEvent(BaseModel):
    """Append-only status history."""

    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="events")
    attempt_id = models.UUIDField(null=True, blank=True)
    from_status = models.CharField(max_length=10, blank=True, default="")
    to_status = models.CharField(max_length=10)
    note = models.CharField(max_length=255, blank=True, default="")
    actor_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]


class GatewayEvent(BaseModel):
    """Every webhook/IPN seen; the unique (gateway, event_id) makes a replay a no-op."""

    gateway = models.CharField(max_length=12)
    event_id = models.CharField(max_length=128)
    kind = models.CharField(max_length=64, blank=True, default="")
    result = models.CharField(max_length=24, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["gateway", "event_id"], name="gateway_event_unique")
        ]


class Refund(BaseModel):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    method = models.CharField(max_length=7)  # gateway | wallet
    reference = models.CharField(max_length=128, blank=True, default="")  # gateway refund id
    reason = models.CharField(max_length=255)
    actor_id = models.UUIDField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=128, unique=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="refund_amount_pos")]
