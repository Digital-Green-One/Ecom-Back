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
