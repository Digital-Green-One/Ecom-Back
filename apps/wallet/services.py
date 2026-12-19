"""Wallet writes. Every mutation locks the wallet row (`select_for_update`), appends a ledger
entry and moves the projection in the same transaction, so concurrent spends cannot overdraw.
Entries are idempotent by `key`: a replay returns the original entry; the same key with different
data is IDEMPOTENCY_CONFLICT. Call inside `transaction.atomic()` or let these open their own.
"""

import uuid
from decimal import Decimal

from django.db import IntegrityError, transaction

from apps.audit import contracts as audit
from apps.identity import contracts as identity
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import publish_event
from apps.wallet.models import Hold, HoldStatus, Kind, LedgerEntry, Wallet

REASONS = ("topup", "refund", "spend", "adjustment")


def _positive(amount: Money) -> Decimal:
    if amount.amount <= 0:
        raise ApiError("INVALID_AMOUNT", 400, "Amount must be greater than zero.")
    return amount.amount


def _locked(user_id: uuid.UUID, currency: str = "BDT") -> Wallet:
    try:
        with transaction.atomic():
            Wallet.objects.get_or_create(user_id=user_id, defaults={"currency": currency})
    except IntegrityError:
        pass  # a concurrent creator won
    return Wallet.objects.select_for_update().get(user_id=user_id)


def _check_currency(wallet: Wallet, amount: Money) -> None:
    if amount.currency != wallet.currency:
        raise ApiError("CURRENCY_MISMATCH", 400, "Wallet currency differs.")


def _replay(wallet: Wallet, key: str, kind: str, amount: Decimal) -> LedgerEntry | None:
    entry = LedgerEntry.objects.filter(idempotency_key=key).first()
    if entry is None:
        return None
    if entry.wallet_id != wallet.pk or entry.kind != kind or entry.amount != amount:
        raise ApiError("IDEMPOTENCY_CONFLICT", 409, "The key was used for a different entry.")
    return entry


def _post(wallet, kind, amount, reason, reference, key, actor_id, note) -> LedgerEntry:
    delta = amount if kind == Kind.CREDIT else -amount
    wallet.balance = wallet.balance + delta
    wallet.save_with_version(wallet.version)
    entry = LedgerEntry.objects.create(
        wallet=wallet,
        kind=kind,
        amount=amount,
        balance_after=wallet.balance,
        reason=reason,
        reference=reference,
        note=note[:255],
        actor_id=actor_id,
        idempotency_key=key,
    )
    publish_event(
        f"wallet.{kind}ed",
        1,
        "wallet",
        wallet.pk,
        {
            "wallet_id": wallet.pk,
            "user_id": wallet.user_id,
            "entry_id": entry.pk,
            "amount": amount,
            "reason": reason,
            "reference": reference,
            "balance_after": wallet.balance,
        },
    )
    return entry


def _available(wallet: Wallet) -> Decimal:
    return wallet.balance - wallet.held


def credit(
    user_id, amount: Money, reason: str, reference: str, key: str, actor_id=None, note: str = ""
) -> LedgerEntry:
    value = _positive(amount)
    with transaction.atomic():
        wallet = _locked(user_id, amount.currency)
        _check_currency(wallet, amount)
        if (entry := _replay(wallet, key, Kind.CREDIT, value)) is not None:
            return entry
        return _post(wallet, Kind.CREDIT, value, reason, reference, key, actor_id, note)


def debit(
    user_id, amount: Money, reason: str, reference: str, key: str, actor_id=None, note: str = ""
) -> LedgerEntry:
    """Spend from the available balance (held funds are not spendable)."""
    value = _positive(amount)
    with transaction.atomic():
        wallet = _locked(user_id, amount.currency)
        _check_currency(wallet, amount)
        if (entry := _replay(wallet, key, Kind.DEBIT, value)) is not None:
            return entry
        if _available(wallet) < value:
            raise _insufficient(wallet)
        return _post(wallet, Kind.DEBIT, value, reason, reference, key, actor_id, note)


def _insufficient(wallet: Wallet) -> ApiError:
    return ApiError(
        "INSUFFICIENT_WALLET_BALANCE",
        409,
        "The wallet balance is too low.",
        {"available": str(_available(wallet))},
    )


def hold(user_id, amount: Money, reference: str) -> Hold:
    """Set funds aside for `reference`. Replaying the same reference returns the same hold."""
    value = _positive(amount)
    with transaction.atomic():
        wallet = _locked(user_id, amount.currency)
        _check_currency(wallet, amount)
        existing = Hold.objects.filter(reference=reference).first()
        if existing is not None:
            if existing.wallet_id != wallet.pk or existing.amount != value:
                raise ApiError("IDEMPOTENCY_CONFLICT", 409, "The reference has another hold.")
            return existing
        if _available(wallet) < value:
            raise _insufficient(wallet)
        wallet.held = wallet.held + value
        wallet.save_with_version(wallet.version)
        return Hold.objects.create(wallet=wallet, reference=reference, amount=value)


def _hold_for_update(reference: str) -> tuple[Wallet, Hold]:
    pk = Hold.objects.filter(reference=reference).values_list("wallet_id", flat=True).first()
    if pk is None:
        raise ApiError("WALLET_HOLD_NOT_FOUND", 404, "No such wallet hold.")
    wallet = Wallet.objects.select_for_update().get(pk=pk)
    return wallet, Hold.objects.select_for_update().get(reference=reference)


def capture(reference: str, reason: str = "spend") -> Hold:
    """Turn the hold into a debit. Idempotent; a released hold cannot be captured."""
    with transaction.atomic():
        wallet, held = _hold_for_update(reference)
        if held.status == HoldStatus.CAPTURED:
            return held
        if held.status == HoldStatus.RELEASED:
            raise ApiError("WALLET_HOLD_NOT_ACTIVE", 409, "The hold was already released.")
        wallet.held = wallet.held - held.amount
        _post(wallet, Kind.DEBIT, held.amount, reason, reference, f"capture:{reference}", None, "")
        held.status = HoldStatus.CAPTURED
        held.save(update_fields=["status", "updated_at"])
        return held


def release(reference: str) -> Hold:
    """Free the held funds. Idempotent; a captured hold cannot be released (refund instead)."""
    with transaction.atomic():
        wallet, held = _hold_for_update(reference)
        if held.status == HoldStatus.RELEASED:
            return held
        if held.status == HoldStatus.CAPTURED:
            raise ApiError("WALLET_HOLD_NOT_ACTIVE", 409, "The hold was already captured.")
        wallet.held = wallet.held - held.amount
        wallet.save_with_version(wallet.version)
        held.status = HoldStatus.RELEASED
        held.save(update_fields=["status", "updated_at"])
        return held


def adjust(actor, user_id, kind: str, amount: Money, reason: str, key: str) -> LedgerEntry:
    """Staff manual correction; the reason is mandatory and the action is audited."""
    if not reason.strip():
        raise ApiError("REASON_REQUIRED", 400, "A reason is required.")
    try:
        identity.get_actor(user_id)  # never open a wallet for an id that is not a user
    except LookupError:
        raise ApiError("USER_NOT_FOUND", 404, "User not found.") from None
    with transaction.atomic():
        fn = credit if kind == Kind.CREDIT else debit
        entry = fn(
            user_id,
            amount,
            "adjustment",
            f"staff:{actor.user_id}",
            f"adjust:{key}",
            actor.user_id,
            reason,
        )
        audit.record(
            f"wallet.adjustment.{kind}",
            "wallet",
            str(entry.wallet_id),
            after={"entry": str(entry.pk), "amount": entry.amount, "reason": reason},
        )
    return entry


def reconcile(user_id) -> bool:
    """True when the projection equals the ledger sum (the nightly job calls this)."""
    wallet = Wallet.objects.filter(user_id=user_id).first()
    if wallet is None:
        return True
    total = Decimal("0")
    for e in LedgerEntry.objects.filter(wallet=wallet).values_list("kind", "amount"):
        total += e[1] if e[0] == Kind.CREDIT else -e[1]
    return total == wallet.balance
