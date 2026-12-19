"""Public surface of wallet for other modules (ordering at checkout, later payments/accounting).
Amounts are `Money`; keys/references make every call safe to repeat."""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from apps.kernel.money import Money
from apps.wallet import seeds, services
from apps.wallet.models import Wallet


@dataclass(frozen=True)
class WalletBalance:
    balance: Decimal
    held: Decimal
    available: Decimal
    currency: str


def balance(user_id: uuid.UUID) -> WalletBalance:
    w = Wallet.objects.filter(user_id=user_id).first()
    if w is None:
        return WalletBalance(Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), "BDT")
    return WalletBalance(w.balance, w.held, w.balance - w.held, w.currency)


def hold(user_id: uuid.UUID, amount: Money, reference: str) -> None:
    """Reserve funds; INSUFFICIENT_WALLET_BALANCE (409) when available is too low."""
    services.hold(user_id, amount, reference)


def capture(reference: str, reason: str = "spend") -> None:
    """Turn the hold into a debit; `reason` labels the ledger entry (spend | withdrawal)."""
    services.capture(reference, reason)


def release(reference: str) -> None:
    services.release(reference)


def credit(user_id: uuid.UUID, amount: Money, reason: str, reference: str, key: str) -> None:
    """Add funds (refund, top-up). Idempotent by `key`."""
    services.credit(user_id, amount, reason, reference, key)


def liability_summary() -> dict:
    """Total customer wallet balances (what the business owes) and the held part."""
    from django.db.models import Count, Sum

    agg = Wallet.objects.aggregate(n=Count("id"), balance=Sum("balance"), held=Sum("held"))
    zero = Decimal("0.00")
    return {
        "wallets": agg["n"],
        "balance": agg["balance"] or zero,
        "held": agg["held"] or zero,
        "currency": "BDT",
    }


def topup_limits() -> tuple[Decimal, Decimal]:
    """(minimum, maximum) accepted for one top-up, manual or online."""
    return services.TOPUP_MIN, services.TOPUP_MAX


def check_topup_amount(amount: Decimal) -> None:
    """TOPUP_AMOUNT_OUT_OF_RANGE (400) outside the limits."""
    services.check_topup_amount(amount)


def seed_wallet(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    """Dev-only demo top-up requests (every status) and staff adjustments (idempotent)."""
    return seeds.seed_wallet(actors)
