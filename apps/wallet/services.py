"""Wallet writes. Every mutation locks the wallet row (`select_for_update`), appends a ledger
entry and moves the projection in the same transaction, so concurrent spends cannot overdraw.
Entries are idempotent by `key`: a replay returns the original entry; the same key with different
data is IDEMPOTENCY_CONFLICT. Call inside `transaction.atomic()` or let these open their own.
"""

import uuid
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.identity import contracts as identity
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import publish_event
from apps.wallet.models import (
    Hold,
    HoldStatus,
    Kind,
    LedgerEntry,
    TopUpRequest,
    TopUpStatus,
    Wallet,
)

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


# --- Top-up requests (manual deposits reviewed by staff) -------------------------------------

TOPUP_MIN = Decimal("10.00")
TOPUP_MAX = Decimal("500000.00")
TOPUP_MAX_PENDING = 5


def _topup_key(request_id) -> str:
    return f"topup-request:{request_id}"


def check_topup_amount(value: Decimal) -> None:
    if not TOPUP_MIN <= value <= TOPUP_MAX:
        raise ApiError(
            "TOPUP_AMOUNT_OUT_OF_RANGE",
            400,
            f"Top-up amount must be between {TOPUP_MIN} and {TOPUP_MAX}.",
            {"min": str(TOPUP_MIN), "max": str(TOPUP_MAX)},
        )


def submit_topup(
    actor, amount: Money, method: str, reference: str, proof_url: str = "", note: str = ""
) -> TopUpRequest:
    """A customer reports an outside payment. Customers only: staff use `adjust`."""
    value = _positive(amount)
    check_topup_amount(value)
    reference = reference.strip().upper()
    with transaction.atomic():
        mine = TopUpRequest.objects.filter(user_id=actor.user_id, status=TopUpStatus.PENDING)
        if mine.count() >= TOPUP_MAX_PENDING:
            raise ApiError(
                "TOPUP_TOO_MANY_PENDING", 409, "Too many top-up requests are awaiting review."
            )
        if (
            reference
            and TopUpRequest.objects.filter(
                method=method,
                reference=reference,
                status__in=[TopUpStatus.PENDING, TopUpStatus.APPROVED],
            ).exists()
        ):
            raise ApiError(
                "TOPUP_REFERENCE_USED", 409, "That payment reference was already submitted."
            )
        try:
            with transaction.atomic():
                row = TopUpRequest.objects.create(
                    user_id=actor.user_id,
                    amount=value,
                    currency=amount.currency,
                    method=method,
                    reference=reference,
                    proof_url=proof_url,
                    note=note[:255],
                )
        except IntegrityError:
            raise ApiError(
                "TOPUP_REFERENCE_USED", 409, "That payment reference was already submitted."
            ) from None
        publish_event(
            "wallet.topup.requested",
            1,
            "topup",
            row.pk,
            {"topup_id": row.pk, "user_id": row.user_id, "amount": value, "method": method},
        )
    return row


def _decidable(request_id) -> TopUpRequest:
    row = TopUpRequest.objects.select_for_update().filter(pk=request_id).first()
    if row is None:
        raise ApiError("TOPUP_NOT_FOUND", 404, "Top-up request not found.")
    return row


def approve_topup(actor, request_id, approved_amount: Money | None, note: str = "") -> TopUpRequest:
    """Credit the wallet through the ledger (one entry, keyed by the request) and mark approved.
    Replaying an approval returns the decided request; approving a rejected one is a conflict."""
    with transaction.atomic():
        row = _decidable(request_id)
        if row.status == TopUpStatus.APPROVED:
            return row
        if row.status != TopUpStatus.PENDING:
            raise ApiError("TOPUP_NOT_PENDING", 409, f"This request is already {row.status}.")
        value = row.amount if approved_amount is None else _positive(approved_amount)
        check_topup_amount(value)
        entry = credit(
            row.user_id,
            Money.of(value, row.currency),
            "topup",
            f"topup:{row.pk}",
            _topup_key(row.pk),
            actor.user_id,
            f"Top-up via {row.method}" + (f" ref {row.reference}" if row.reference else ""),
        )
        row.status = TopUpStatus.APPROVED
        row.approved_amount = value
        row.decided_by, row.decided_at = actor.user_id, timezone.now()
        row.decision_note, row.entry_id = note[:255], entry.pk
        row.save_with_version(row.version)
        audit.record(
            "wallet.topup.approved",
            "topup",
            str(row.pk),
            before={"status": "pending", "requested": row.amount},
            after={"status": "approved", "amount": value, "entry": str(entry.pk), "note": note},
        )
        publish_event(
            "wallet.topup.approved",
            1,
            "topup",
            row.pk,
            {"topup_id": row.pk, "user_id": row.user_id, "amount": value, "entry_id": entry.pk},
        )
    return row


def reject_topup(actor, request_id, reason: str) -> TopUpRequest:
    if not reason.strip():
        raise ApiError("REASON_REQUIRED", 400, "A reason is required.")
    with transaction.atomic():
        row = _decidable(request_id)
        if row.status == TopUpStatus.REJECTED:
            return row
        if row.status != TopUpStatus.PENDING:
            raise ApiError("TOPUP_NOT_PENDING", 409, f"This request is already {row.status}.")
        row.status = TopUpStatus.REJECTED
        row.decided_by, row.decided_at = actor.user_id, timezone.now()
        row.decision_note = reason.strip()[:255]
        row.save_with_version(row.version)
        audit.record(
            "wallet.topup.rejected",
            "topup",
            str(row.pk),
            before={"status": "pending"},
            after={"status": "rejected", "reason": row.decision_note},
        )
        publish_event(
            "wallet.topup.rejected",
            1,
            "topup",
            row.pk,
            {
                "topup_id": row.pk,
                "user_id": row.user_id,
                "amount": row.amount,
                "reason": row.decision_note,
            },
        )
    return row


def cancel_topup(actor, request_id) -> TopUpRequest:
    """The customer withdraws a request that has not been reviewed yet."""
    with transaction.atomic():
        row = _decidable(request_id)
        if row.user_id != actor.user_id:
            raise ApiError("TOPUP_NOT_FOUND", 404, "Top-up request not found.")
        if row.status == TopUpStatus.CANCELLED:
            return row
        if row.status != TopUpStatus.PENDING:
            raise ApiError("TOPUP_NOT_PENDING", 409, f"This request is already {row.status}.")
        row.status = TopUpStatus.CANCELLED
        row.save_with_version(row.version)
        audit.record("wallet.topup.cancelled", "topup", str(row.pk))
    return row
