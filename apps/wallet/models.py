"""Wallet models. `LedgerEntry` is the append-only source of truth (DB triggers forbid UPDATE and
DELETE); `Wallet.balance`/`held` are a projection changed only together with an entry, under the
wallet row lock, and CHECK constraints keep them sane even if a code path forgets.
"""

from django.db import models
from django.db.models import F, Q

from apps.kernel.models import BaseModel, VersionedModel


class Wallet(VersionedModel):
    user_id = models.UUIDField(unique=True)
    currency = models.CharField(max_length=3, default="BDT")
    balance = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    held = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(balance__gte=0, held__gte=0) & Q(held__lte=F("balance")),
                name="wallet_balance_sane",
            )
        ]


class Kind(models.TextChoices):
    CREDIT = "credit", "Credit"
    DEBIT = "debit", "Debit"


class LedgerEntry(BaseModel):
    wallet = models.ForeignKey(Wallet, on_delete=models.PROTECT, related_name="entries")
    kind = models.CharField(max_length=6, choices=Kind.choices)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    balance_after = models.DecimalField(max_digits=14, decimal_places=2)
    reason = models.CharField(max_length=30)  # topup | refund | spend | adjustment
    reference = models.CharField(max_length=80, blank=True, default="")  # e.g. order:<uuid>
    note = models.CharField(max_length=255, blank=True, default="")
    actor_id = models.UUIDField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=128, unique=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["wallet", "-created_at"], name="wallet_entry_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="ledger_amount_positive"),
            models.CheckConstraint(
                condition=Q(balance_after__gte=0), name="ledger_balance_after_nonneg"
            ),
        ]


class HoldStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    CAPTURED = "captured", "Captured"
    RELEASED = "released", "Released"


class Hold(BaseModel):
    """Funds set aside for a reference (an order). Active holds count against `available`."""

    wallet = models.ForeignKey(Wallet, on_delete=models.PROTECT, related_name="holds")
    reference = models.CharField(max_length=80, unique=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    status = models.CharField(max_length=8, choices=HoldStatus.choices, default=HoldStatus.ACTIVE)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="hold_amount_pos")]


class TopUpStatus(models.TextChoices):
    PENDING = "pending", "Pending review"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    CANCELLED = "cancelled", "Cancelled"


class TopUpMethod(models.TextChoices):
    BKASH = "bkash", "bKash"
    NAGAD = "nagad", "Nagad"
    ROCKET = "rocket", "Rocket"
    BANK = "bank", "Bank transfer"
    CASH = "cash", "Cash deposit"
    OTHER = "other", "Other"


class TopUpRequest(VersionedModel):
    """A customer's claim that they paid money outside the site. Nothing is credited until staff
    approve: approval posts one ledger credit keyed by the request id (the key lives in the domain,
    so two staff approving at once, or a retried call, still credit exactly once)."""

    user_id = models.UUIDField(db_index=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default="BDT")
    method = models.CharField(max_length=8, choices=TopUpMethod.choices)
    reference = models.CharField(max_length=80, blank=True, default="")  # sender txn id / slip no.
    proof_url = models.URLField(max_length=500, blank=True, default="")
    note = models.CharField(max_length=255, blank=True, default="")  # customer's note
    status = models.CharField(
        max_length=10, choices=TopUpStatus.choices, default=TopUpStatus.PENDING
    )
    approved_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    decided_by = models.UUIDField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=255, blank=True, default="")  # reject reason etc.
    entry_id = models.UUIDField(null=True, blank=True)  # the ledger credit, once approved

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "-created_at"], name="topup_status_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="topup_amount_positive"),
            # One live claim per payment reference: the same bKash TrxID cannot be redeemed twice.
            models.UniqueConstraint(
                fields=["method", "reference"],
                condition=~Q(reference="") & Q(status__in=["pending", "approved"]),
                name="topup_reference_live_unique",
            ),
        ]
