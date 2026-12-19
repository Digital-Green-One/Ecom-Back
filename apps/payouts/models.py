"""Payout models. A `PayoutBatch` groups `PayoutItem`s that finance pays out through a bank or
mobile-money portal (the `manual` provider) after maker-checker approval. Every status change of
a batch, item or withdrawal request appends a `PayoutStatusHistory` row (append-only, DB triggers).
`WithdrawalRequest` is a customer asking to cash out wallet funds: the funds are held in the
wallet ledger (never just checked) until the payout is paid (capture) or fails/is rejected
(release). `ExchangeRate` is a staff-managed, append-only rate history used for display only.
Private to the module: no cross-module foreign keys (ids are plain UUIDs).
"""

from django.db import models
from django.db.models import Q

from apps.kernel.models import BaseModel, VersionedModel


class Method(models.TextChoices):
    BANK = "bank", "Bank transfer"
    BKASH = "bkash", "bKash"
    NAGAD = "nagad", "Nagad"
    CASH = "cash", "Cash"


class Purpose(models.TextChoices):
    VENDOR = "vendor", "Vendor payment"
    EMPLOYEE = "employee", "Employee pay"
    CUSTOMER_WITHDRAWAL = "customer_withdrawal", "Customer withdrawal"
    REFUND = "refund", "Refund"


class BatchStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    SUBMITTED = "submitted", "Submitted"
    APPROVED = "approved", "Approved"
    PROCESSING = "processing", "Processing"
    PAID = "paid", "Paid"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"


class ItemStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    PAID = "paid", "Paid"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"


class WithdrawalStatus(models.TextChoices):
    REQUESTED = "requested", "Requested"
    APPROVED = "approved", "Approved"  # placed in a batch, funds still held
    REJECTED = "rejected", "Rejected"
    PAID = "paid", "Paid"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"


class PayoutBatch(VersionedModel):
    number = models.CharField(max_length=16, unique=True)
    name = models.CharField(max_length=120)
    status = models.CharField(max_length=12, choices=BatchStatus.choices, default="draft")
    provider = models.CharField(max_length=20, default="manual")
    provider_ref = models.CharField(max_length=120, blank=True, default="")
    source = models.CharField(max_length=10, default="manual")  # manual | csv | xlsx | withdrawals
    note = models.CharField(max_length=255, blank=True, default="")
    total_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    item_count = models.PositiveIntegerField(default=0)
    created_by = models.UUIDField()
    submitted_by = models.UUIDField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.UUIDField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "-created_at"], name="payout_batch_status_idx")]


class WithdrawalRequest(VersionedModel):
    number = models.CharField(max_length=16, unique=True)
    user_id = models.UUIDField(db_index=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default="BDT")
    method = models.CharField(max_length=8, choices=Method.choices)
    account_name = models.CharField(max_length=120)
    account_ref = models.CharField(max_length=64)
    status = models.CharField(
        max_length=10, choices=WithdrawalStatus.choices, default=WithdrawalStatus.REQUESTED
    )
    decision_reason = models.CharField(max_length=255, blank=True, default="")
    decided_by = models.UUIDField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    txn_ref = models.CharField(max_length=120, blank=True, default="")

    @property
    def hold_reference(self) -> str:
        return f"withdrawal:{self.pk}"

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "-created_at"], name="withdrawal_status_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="withdrawal_amount_pos")
        ]


class PayoutItem(VersionedModel):
    batch = models.ForeignKey(PayoutBatch, on_delete=models.PROTECT, related_name="items")
    line_no = models.PositiveIntegerField()
    payee_name = models.CharField(max_length=120)
    method = models.CharField(max_length=8, choices=Method.choices)
    account_ref = models.CharField(max_length=64, blank=True, default="")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default="BDT")
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    reference = models.CharField(max_length=120, blank=True, default="")
    status = models.CharField(max_length=10, choices=ItemStatus.choices, default="pending")
    txn_ref = models.CharField(max_length=120, blank=True, default="")
    failure_reason = models.CharField(max_length=255, blank=True, default="")
    paid_at = models.DateTimeField(null=True, blank=True)
    withdrawal = models.ForeignKey(
        WithdrawalRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="items"
    )

    class Meta:
        ordering = ["line_no"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "line_no"], name="payout_item_line_uniq"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="payout_item_amount_pos"),
            # A withdrawal sits in at most one live (pending or paid) item; a cancelled or failed
            # item frees it to be batched again.
            models.UniqueConstraint(
                fields=["withdrawal"],
                condition=Q(withdrawal__isnull=False, status__in=["pending", "paid"]),
                name="payout_item_live_withdrawal_uniq",
            ),
        ]


class PayoutStatusHistory(BaseModel):
    """Append-only trail of status changes (DB triggers forbid UPDATE and DELETE)."""

    batch = models.ForeignKey(
        PayoutBatch, null=True, blank=True, on_delete=models.PROTECT, related_name="history"
    )
    item = models.ForeignKey(
        PayoutItem, null=True, blank=True, on_delete=models.PROTECT, related_name="history"
    )
    withdrawal = models.ForeignKey(
        WithdrawalRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="history"
    )
    from_status = models.CharField(max_length=12, blank=True, default="")
    to_status = models.CharField(max_length=12)
    actor_id = models.UUIDField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["created_at", "id"]


class ExchangeRate(BaseModel):
    """`rate` is BDT per 1 unit of `currency` (USD 122.50 means 1 USD = 122.50 BDT). Rows are
    never edited: a new rate is a new row, and the one with the latest `effective_from` that is
    not in the future is current. Display only: money in the system stays BDT."""

    currency = models.CharField(max_length=3)
    rate = models.DecimalField(max_digits=18, decimal_places=6)
    effective_from = models.DateTimeField()
    source_note = models.CharField(max_length=255, blank=True, default="")
    created_by = models.UUIDField()

    class Meta:
        ordering = ["-effective_from", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["currency", "effective_from"], name="fx_rate_uniq"),
            models.CheckConstraint(condition=Q(rate__gt=0), name="fx_rate_positive"),
        ]
