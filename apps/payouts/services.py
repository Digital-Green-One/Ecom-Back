"""Payout writes. Services own `transaction.atomic`.

Money rules: every amount is BDT `Money`; funds a customer asked to withdraw are held in the
wallet ledger when requested (so they cannot be spent twice), captured when the payout is marked
paid and released when it is rejected, cancelled or fails. Batches need a second person: whoever
created or submitted a batch cannot approve it. Status changes append history rows and publish
outbox events; paid items publish `payout.item_paid`, which accounting posts.
"""

import secrets
from datetime import datetime
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import publish_event
from apps.payouts import files, providers
from apps.payouts.models import (
    BatchStatus,
    ExchangeRate,
    ItemStatus,
    Method,
    PayoutBatch,
    PayoutItem,
    PayoutStatusHistory,
    Purpose,
    WithdrawalRequest,
    WithdrawalStatus,
)
from apps.wallet import contracts as wallet

FINANCE_ROLES = ("admin", "finance")
MIN_WITHDRAWAL = Decimal("100.00")
MAX_WITHDRAWAL = Decimal("500000.00")
MAX_OPEN_WITHDRAWALS = 5
WITHDRAWAL_METHODS = (Method.BANK, Method.BKASH, Method.NAGAD)
EDITABLE = (BatchStatus.DRAFT,)
CANCELLABLE = (BatchStatus.DRAFT, BatchStatus.SUBMITTED, BatchStatus.APPROVED)
FX_LARGE_CHANGE = Decimal("0.5")


def _require_finance(actor: Actor) -> None:
    if not actor.has_role(*FINANCE_ROLES):
        raise ApiError("FORBIDDEN", 403, "Only finance or admin may do this.")


def _number(prefix: str) -> str:
    return prefix + secrets.token_hex(4).upper()


def _history(actor_id, to_status: str, from_status: str = "", note: str = "", **target) -> None:
    PayoutStatusHistory.objects.create(
        from_status=from_status, to_status=to_status, actor_id=actor_id, note=note[:255], **target
    )


def _locked_batch(batch_id) -> PayoutBatch:
    batch = PayoutBatch.objects.select_for_update().filter(pk=batch_id).first()
    if batch is None:
        raise ApiError("PAYOUT_BATCH_NOT_FOUND", 404, "Payout batch not found.")
    return batch


def _wrong_state(batch: PayoutBatch, wanted: str) -> ApiError:
    return ApiError(
        "PAYOUT_BATCH_INVALID_STATE",
        409,
        f"The batch is {batch.status}; this needs a {wanted} batch.",
        {"batch_status": batch.status},
    )


def _move_batch(batch: PayoutBatch, to: str, actor_id, note: str = "") -> None:
    before = batch.status
    batch.status = to
    batch.save_with_version(batch.version)
    _history(actor_id, to, before, note, batch=batch)
    publish_event(
        "payout.batch.status_changed",
        1,
        "payout_batch",
        batch.pk,
        {
            "batch_id": batch.pk,
            "number": batch.number,
            "from": before,
            "to": to,
            "total_amount": batch.total_amount,
            "item_count": batch.item_count,
        },
    )


# ---------------------------------------------------------------- batches


def validate_items(raw_items: list[dict]) -> list[dict]:
    """Clean manually supplied item dicts; all row problems come back at once (422)."""
    if not raw_items:
        raise ApiError("PAYOUT_ITEMS_INVALID", 422, "A batch needs at least one item.")
    if len(raw_items) > files.MAX_ROWS:
        raise ApiError("PAYOUT_ITEMS_INVALID", 422, f"At most {files.MAX_ROWS} items per batch.")
    errors, cleaned = [], []
    for number, raw in enumerate(raw_items, start=1):
        row_errors, item = files.validate_instruction(raw)
        errors += [{"row": number, "field": f, "message": m} for f, m in row_errors]
        if not row_errors:
            cleaned.append({"row": number, **item})
    if errors:
        raise ApiError("PAYOUT_ITEMS_INVALID", 422, "Some items are invalid.", {"errors": errors})
    return cleaned


def create_batch(
    actor: Actor, name: str, items: list[dict], source: str = "manual", note: str = ""
) -> PayoutBatch:
    """A draft batch from already validated items (see `validate_items`)."""
    _require_finance(actor)
    if not name.strip():
        raise ApiError("VALIDATION_ERROR", 400, "A batch name is required.")
    with transaction.atomic():
        batch = PayoutBatch.objects.create(
            number=_number("PB"),
            name=name.strip()[:120],
            source=source,
            note=note[:255],
            created_by=actor.user_id,
            total_amount=sum((i["amount"].amount for i in items), Decimal("0.00")),
            item_count=len(items),
        )
        PayoutItem.objects.bulk_create(
            PayoutItem(
                batch=batch,
                line_no=n,
                payee_name=i["payee_name"],
                method=i["method"],
                account_ref=i["account_ref"],
                amount=i["amount"].amount,
                purpose=i["purpose"],
                reference=i["reference"],
            )
            for n, i in enumerate(items, start=1)
        )
        _history(actor.user_id, BatchStatus.DRAFT, "", f"created from {source}", batch=batch)
        audit.record(
            "payout.batch.create",
            "payout_batch",
            str(batch.pk),
            after={"number": batch.number, "items": len(items), "total": batch.total_amount},
        )
        publish_event(
            "payout.batch.created",
            1,
            "payout_batch",
            batch.pk,
            {"batch_id": batch.pk, "number": batch.number, "total_amount": batch.total_amount},
        )
    return batch


def preview_import(filename: str, data: bytes) -> dict:
    """Dry run: parse and validate a file without writing anything."""
    header, rows = files.read_table(filename, data)
    parsed = files.parse_instructions(header, rows)
    total = sum((r["amount"].amount for r in parsed.rows), Decimal("0.00"))
    return {
        "ok": not parsed.errors and bool(parsed.rows),
        "total_rows": len(rows),
        "valid_rows": len(parsed.rows),
        "total_amount": total,
        "rows": parsed.rows,
        "errors": [vars(e) for e in parsed.errors],
    }


def import_batch(
    actor: Actor, name: str, filename: str, data: bytes, note: str = ""
) -> PayoutBatch:
    """Commit an upload as a draft batch. All rows must be valid: nothing is created otherwise."""
    _require_finance(actor)
    header, rows = files.read_table(filename, data)
    parsed = files.parse_instructions(header, rows)
    if parsed.errors or not parsed.rows:
        raise ApiError(
            "PAYOUT_IMPORT_INVALID",
            422,
            "The file has errors; fix them and upload again."
            if parsed.errors
            else "The file has no data rows.",
            {"errors": [vars(e) for e in parsed.errors]},
        )
    source = "xlsx" if filename.lower().endswith(".xlsx") else "csv"
    return create_batch(actor, name, parsed.rows, source, note)


def submit_batch(actor: Actor, batch_id) -> PayoutBatch:
    _require_finance(actor)
    with transaction.atomic():
        batch = _locked_batch(batch_id)
        if batch.status != BatchStatus.DRAFT:
            raise _wrong_state(batch, "draft")
        if batch.item_count < 1:
            raise ApiError("PAYOUT_BATCH_EMPTY", 409, "The batch has no items.")
        batch.submitted_by = actor.user_id
        batch.submitted_at = timezone.now()
        _move_batch(batch, BatchStatus.SUBMITTED, actor.user_id)
    return batch


def approve_batch(actor: Actor, batch_id) -> PayoutBatch:
    """Maker-checker: neither the creator nor the submitter may approve."""
    _require_finance(actor)
    with transaction.atomic():
        batch = _locked_batch(batch_id)
        if batch.status != BatchStatus.SUBMITTED:
            raise _wrong_state(batch, "submitted")
        if actor.user_id in (batch.created_by, batch.submitted_by):
            raise ApiError(
                "PAYOUT_MAKER_CHECKER",
                403,
                "A batch must be approved by someone who did not create or submit it.",
            )
        batch.approved_by = actor.user_id
        batch.approved_at = timezone.now()
        _move_batch(batch, BatchStatus.APPROVED, actor.user_id)
        audit.record(
            "payout.batch.approve",
            "payout_batch",
            str(batch.pk),
            after={"number": batch.number, "total": batch.total_amount},
        )
    return batch


def _items(batch: PayoutBatch, **filters):
    return PayoutItem.objects.select_for_update().filter(batch=batch, **filters)


def cancel_batch(actor: Actor, batch_id, reason: str) -> PayoutBatch:
    """Before any money moves. Held withdrawals go back to the queue with their hold intact."""
    _require_finance(actor)
    if not reason.strip():
        raise ApiError("REASON_REQUIRED", 400, "A reason is required.")
    with transaction.atomic():
        batch = _locked_batch(batch_id)
        if batch.status == BatchStatus.CANCELLED:
            return batch
        if batch.status not in CANCELLABLE:
            raise _wrong_state(batch, "draft, submitted or approved")
        for item in _items(batch):
            item.status = ItemStatus.CANCELLED
            item.save_with_version(item.version)
            _history(actor.user_id, "cancelled", "pending", reason, batch=batch, item=item)
            if item.withdrawal_id:
                _withdrawal_back_to_queue(actor.user_id, item.withdrawal_id, reason)
        _move_batch(batch, BatchStatus.CANCELLED, actor.user_id, reason)
        batch.completed_at = timezone.now()
        batch.save_with_version(batch.version)
        audit.record(
            "payout.batch.cancel", "payout_batch", str(batch.pk), after={"reason": reason[:255]}
        )
    return batch


def process_batch(actor: Actor, batch_id, provider_code: str = "manual") -> PayoutBatch:
    """Hand an approved batch to its provider. `manual` calls nobody: finance pays offline."""
    _require_finance(actor)
    provider = providers.get_provider(provider_code)
    with transaction.atomic():
        batch = _locked_batch(batch_id)
        if batch.status != BatchStatus.APPROVED:
            raise _wrong_state(batch, "approved")
        submitted = [
            providers.SubmittedItem(
                str(i.pk), i.payee_name, i.method, i.account_ref, i.amount, i.reference
            )
            for i in PayoutItem.objects.filter(batch=batch, status=ItemStatus.PENDING)
        ]
        result = provider.submit(batch.number, submitted)
        batch.provider = provider.code
        batch.provider_ref = result.provider_ref
        _move_batch(batch, BatchStatus.PROCESSING, actor.user_id, f"provider {provider.code}")
    return batch


def batch_export_rows(batch: PayoutBatch) -> list[dict]:
    return [
        {
            "item_ref": str(i.pk),
            "line_no": i.line_no,
            "payee_name": i.payee_name,
            "method": i.method,
            "account_ref": i.account_ref,
            "amount": f"{i.amount:.2f}",
            "purpose": i.purpose,
            "reference": i.reference,
        }
        for i in batch.items.order_by("line_no")
    ]


def export_batch(actor: Actor, batch_id, fmt: str) -> tuple[str, bytes, str]:
    """(filename, bytes, content type) of an approved (or later) batch for the bank/MFS portal."""
    _require_finance(actor)
    batch = PayoutBatch.objects.filter(pk=batch_id).first()
    if batch is None:
        raise ApiError("PAYOUT_BATCH_NOT_FOUND", 404, "Payout batch not found.")
    if batch.status not in (BatchStatus.APPROVED, BatchStatus.PROCESSING, BatchStatus.PAID):
        raise ApiError(
            "PAYOUT_BATCH_INVALID_STATE", 409, "Only approved batches can be exported.",
            {"batch_status": batch.status},
        )  # fmt: skip
    rows = batch_export_rows(batch)
    audit.record("payout.batch.export", "payout_batch", str(batch.pk), after={"format": fmt})
    if fmt == "xlsx":
        return (
            f"{batch.number}.xlsx",
            files.export_xlsx(rows),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    return f"{batch.number}.csv", files.export_csv(rows), "text/csv; charset=utf-8"


# ---------------------------------------------------------------- item results


def _complete_if_done(batch: PayoutBatch, actor_id) -> None:
    if PayoutItem.objects.filter(batch=batch, status=ItemStatus.PENDING).exists():
        return
    paid = PayoutItem.objects.filter(batch=batch, status=ItemStatus.PAID).exists()
    batch.completed_at = timezone.now()
    _move_batch(batch, BatchStatus.PAID if paid else BatchStatus.FAILED, actor_id)


def _pay_item(actor: Actor, batch: PayoutBatch, item: PayoutItem, txn_ref: str, paid_at) -> bool:
    """Mark one pending item paid (batch row already locked). False when it already was."""
    if item.status == ItemStatus.PAID:
        if item.txn_ref != txn_ref:
            raise ApiError(
                "PAYOUT_ITEM_ALREADY_PAID",
                409,
                "The item was already paid with a different reference.",
                {"txn_ref": item.txn_ref},
            )
        return False
    if item.status != ItemStatus.PENDING:
        raise ApiError("PAYOUT_ITEM_NOT_PENDING", 409, f"The item is {item.status}.")
    if batch.status != BatchStatus.PROCESSING:
        raise _wrong_state(batch, "processing")
    item.status = ItemStatus.PAID
    item.txn_ref = txn_ref
    item.paid_at = paid_at or timezone.now()
    item.save_with_version(item.version)
    _history(actor.user_id, "paid", "pending", txn_ref, batch=batch, item=item)
    if item.withdrawal_id:
        _withdrawal_paid(actor.user_id, item.withdrawal_id, txn_ref, item.paid_at)
    publish_event(
        "payout.item_paid",
        1,
        "payout_item",
        item.pk,
        {
            "item_id": item.pk,
            "batch_id": batch.pk,
            "batch_number": batch.number,
            "purpose": item.purpose,
            "method": item.method,
            "amount": item.amount,
            "reference": item.reference,
            "txn_ref": txn_ref,
        },
    )
    return True


def _fail_item(actor: Actor, batch: PayoutBatch, item: PayoutItem, reason: str) -> bool:
    if item.status == ItemStatus.FAILED:
        return False
    if item.status != ItemStatus.PENDING:
        raise ApiError("PAYOUT_ITEM_NOT_PENDING", 409, f"The item is {item.status}.")
    if batch.status != BatchStatus.PROCESSING:
        raise _wrong_state(batch, "processing")
    item.status = ItemStatus.FAILED
    item.failure_reason = reason[:255]
    item.save_with_version(item.version)
    _history(actor.user_id, "failed", "pending", reason, batch=batch, item=item)
    if item.withdrawal_id:
        _withdrawal_failed(actor.user_id, item.withdrawal_id, reason)
    publish_event(
        "payout.item_failed",
        1,
        "payout_item",
        item.pk,
        {"item_id": item.pk, "batch_id": batch.pk, "amount": item.amount, "reason": reason[:255]},
    )
    return True


def _item_in_locked_batch(item_id) -> tuple[PayoutBatch, PayoutItem]:
    batch_id = PayoutItem.objects.filter(pk=item_id).values_list("batch_id", flat=True).first()
    if batch_id is None:
        raise ApiError("PAYOUT_ITEM_NOT_FOUND", 404, "Payout item not found.")
    batch = _locked_batch(batch_id)
    item = PayoutItem.objects.select_for_update().get(pk=item_id)
    return batch, item


def mark_item_paid(
    actor: Actor, item_id, txn_ref: str, paid_at: datetime | None = None
) -> PayoutItem:
    """Idempotent: repeating it with the same reference changes nothing."""
    _require_finance(actor)
    txn_ref = txn_ref.strip()
    if not txn_ref or len(txn_ref) > 120:
        raise ApiError("VALIDATION_ERROR", 400, "A bank or transaction reference is required.")
    with transaction.atomic():
        batch, item = _item_in_locked_batch(item_id)
        if _pay_item(actor, batch, item, txn_ref, paid_at):
            audit.record(
                "payout.item.paid",
                "payout_item",
                str(item.pk),
                after={"txn_ref": txn_ref, "amount": item.amount},
            )
            _complete_if_done(batch, actor.user_id)
    return item


def mark_item_failed(actor: Actor, item_id, reason: str) -> PayoutItem:
    _require_finance(actor)
    if not reason.strip():
        raise ApiError("REASON_REQUIRED", 400, "A reason is required.")
    with transaction.atomic():
        batch, item = _item_in_locked_batch(item_id)
        if _fail_item(actor, batch, item, reason.strip()):
            audit.record(
                "payout.item.failed", "payout_item", str(item.pk), after={"reason": reason[:255]}
            )
            _complete_if_done(batch, actor.user_id)
    return item


def mark_batch_paid(actor: Actor, batch_id, txn_ref: str) -> PayoutBatch:
    """Bank paid the whole batch under one reference: mark every pending item paid with it."""
    _require_finance(actor)
    txn_ref = txn_ref.strip()
    if not txn_ref or len(txn_ref) > 120:
        raise ApiError("VALIDATION_ERROR", 400, "A bank or transaction reference is required.")
    with transaction.atomic():
        batch = _locked_batch(batch_id)
        if batch.status == BatchStatus.PAID:
            if PayoutItem.objects.filter(
                batch=batch, status=ItemStatus.PAID, txn_ref=txn_ref
            ).exists():
                return batch
            raise ApiError(
                "PAYOUT_ITEM_ALREADY_PAID", 409, "The batch was paid with another reference."
            )
        if batch.status != BatchStatus.PROCESSING:
            raise _wrong_state(batch, "processing")
        for item in _items(batch, status=ItemStatus.PENDING):
            _pay_item(actor, batch, item, txn_ref, None)
        audit.record("payout.batch.paid", "payout_batch", str(batch.pk), after={"txn_ref": txn_ref})
        _complete_if_done(batch, actor.user_id)
    return batch


def reconcile_results(actor: Actor, batch_id, filename: str, data: bytes, dry_run: bool) -> dict:
    """Apply (or preview) a paid-results file: item_ref, status, txn_ref, failure_reason.

    All-or-nothing: with any row error nothing is changed. Items the file does not mention stay
    pending. Re-uploading the same file is a no-op (rows report `unchanged`).
    """
    _require_finance(actor)
    header, rows = files.read_table(filename, data)
    parsed = files.parse_results(header, rows)
    errors = [vars(e) for e in parsed.errors]
    with transaction.atomic():
        batch = _locked_batch(batch_id)
        if batch.status not in (BatchStatus.PROCESSING, BatchStatus.PAID, BatchStatus.FAILED):
            raise _wrong_state(batch, "processing")
        by_id = {str(i.pk): i for i in PayoutItem.objects.select_for_update().filter(batch=batch)}
        plan = []
        for r in parsed.rows:
            item = by_id.get(r["item_ref"])
            outcome = None
            if item is None:
                errors.append(
                    {"row": r["row"], "field": "item_ref", "message": "not in this batch"}
                )
                continue
            if r["amount"] is not None and r["amount"].amount != item.amount:
                errors.append(
                    {"row": r["row"], "field": "amount", "message": f"differs from {item.amount}"}
                )
                continue
            if r["status"] == "paid":
                if item.status == ItemStatus.PENDING:
                    outcome = "will_pay"
                elif item.status == ItemStatus.PAID and item.txn_ref == r["txn_ref"]:
                    outcome = "unchanged"
            else:
                if item.status == ItemStatus.PENDING:
                    outcome = "will_fail"
                elif item.status == ItemStatus.FAILED:
                    outcome = "unchanged"
            if outcome is None:
                errors.append(
                    {
                        "row": r["row"],
                        "field": "status",
                        "message": f"item is already {item.status}",
                    }
                )
                continue
            plan.append((r, item, outcome))
        mentioned = {r["item_ref"] for r in parsed.rows}
        summary = {
            "ok": not errors,
            "total_rows": len(rows),
            "errors": errors,
            "rows": [
                {"row": r["row"], "item_ref": r["item_ref"], "outcome": o, "txn_ref": r["txn_ref"]}
                for r, _, o in plan
            ],
            "pay": sum(1 for _, _, o in plan if o == "will_pay"),
            "fail": sum(1 for _, _, o in plan if o == "will_fail"),
            "unchanged": sum(1 for _, _, o in plan if o == "unchanged"),
            "still_pending": sum(
                1 for k, i in by_id.items() if i.status == ItemStatus.PENDING and k not in mentioned
            ),
            "applied": False,
        }
        if dry_run:
            return summary
        if errors:
            raise ApiError(
                "PAYOUT_RESULTS_INVALID",
                422,
                "The results file has errors; nothing was applied.",
                {"errors": errors},
            )
        for r, item, outcome in plan:
            if outcome == "will_pay":
                _pay_item(actor, batch, item, r["txn_ref"], None)
            elif outcome == "will_fail":
                _fail_item(actor, batch, item, r["failure_reason"])
        audit.record(
            "payout.batch.reconcile",
            "payout_batch",
            str(batch.pk),
            after={"paid": summary["pay"], "failed": summary["fail"]},
        )
        if batch.status == BatchStatus.PROCESSING:
            _complete_if_done(batch, actor.user_id)
        summary["applied"] = True
    return summary


# ---------------------------------------------------------------- withdrawals


def request_withdrawal(
    actor: Actor, amount: Money, method: str, account_name: str, account_ref: str
) -> WithdrawalRequest:
    """A customer asks to cash out wallet funds. The amount is held at once (409
    INSUFFICIENT_WALLET_BALANCE when not available), so it cannot be spent while pending."""
    if method not in WITHDRAWAL_METHODS:
        raise ApiError("VALIDATION_ERROR", 400, "Choose bank, bKash or Nagad.")
    if not MIN_WITHDRAWAL <= amount.amount <= MAX_WITHDRAWAL:
        raise ApiError(
            "INVALID_AMOUNT",
            400,
            f"Withdrawals must be between {MIN_WITHDRAWAL} and {MAX_WITHDRAWAL} BDT.",
        )
    name = account_name.strip()
    if not name or len(name) > 120:
        raise ApiError("VALIDATION_ERROR", 400, "The account holder name is required.")
    try:
        ref = files.normalize_account_ref(method, account_ref)
    except ValueError as exc:
        raise ApiError("VALIDATION_ERROR", 400, f"Account: {exc}.") from None
    with transaction.atomic():
        open_count = WithdrawalRequest.objects.filter(
            user_id=actor.user_id,
            status__in=[WithdrawalStatus.REQUESTED, WithdrawalStatus.APPROVED],
        ).count()
        if open_count >= MAX_OPEN_WITHDRAWALS:
            raise ApiError("WITHDRAWAL_LIMIT_REACHED", 409, "Too many open withdrawal requests.")
        wd = WithdrawalRequest.objects.create(
            number=_number("WD"),
            user_id=actor.user_id,
            amount=amount.amount,
            method=method,
            account_name=name,
            account_ref=ref,
        )
        wallet.hold(actor.user_id, amount, wd.hold_reference)
        _history(actor.user_id, WithdrawalStatus.REQUESTED, "", withdrawal=wd)
        publish_event(
            "withdrawal.requested",
            1,
            "withdrawal",
            wd.pk,
            {
                "withdrawal_id": wd.pk,
                "user_id": wd.user_id,
                "number": wd.number,
                "amount": wd.amount,
            },
        )
    return wd


def _locked_withdrawal(withdrawal_id) -> WithdrawalRequest:
    wd = WithdrawalRequest.objects.select_for_update().filter(pk=withdrawal_id).first()
    if wd is None:
        raise ApiError("WITHDRAWAL_NOT_FOUND", 404, "Withdrawal request not found.")
    return wd


def _wd_event(kind: str, wd: WithdrawalRequest, **extra) -> None:
    publish_event(
        f"withdrawal.{kind}",
        1,
        "withdrawal",
        wd.pk,
        {
            "withdrawal_id": wd.pk,
            "user_id": wd.user_id,
            "number": wd.number,
            "amount": wd.amount,
            **extra,
        },
    )


def _wd_move(wd: WithdrawalRequest, to: str, actor_id, note: str = "") -> None:
    before = wd.status
    wd.status = to
    wd.save_with_version(wd.version)
    _history(actor_id, to, before, note, withdrawal=wd)


def cancel_own_withdrawal(actor: Actor, withdrawal_id) -> WithdrawalRequest:
    with transaction.atomic():
        wd = _locked_withdrawal(withdrawal_id)
        if wd.user_id != actor.user_id:
            raise ApiError("WITHDRAWAL_NOT_FOUND", 404, "Withdrawal request not found.")
        if wd.status == WithdrawalStatus.CANCELLED:
            return wd
        if wd.status != WithdrawalStatus.REQUESTED:
            raise ApiError("WITHDRAWAL_INVALID_STATE", 409, f"The request is {wd.status}.")
        wallet.release(wd.hold_reference)
        _wd_move(wd, WithdrawalStatus.CANCELLED, actor.user_id, "cancelled by customer")
        _wd_event("cancelled", wd)
    return wd


def reject_withdrawal(actor: Actor, withdrawal_id, reason: str) -> WithdrawalRequest:
    _require_finance(actor)
    if not reason.strip():
        raise ApiError("REASON_REQUIRED", 400, "A reason is required.")
    with transaction.atomic():
        wd = _locked_withdrawal(withdrawal_id)
        if wd.status == WithdrawalStatus.REJECTED:
            return wd
        if wd.status != WithdrawalStatus.REQUESTED:
            raise ApiError("WITHDRAWAL_INVALID_STATE", 409, f"The request is {wd.status}.")
        wallet.release(wd.hold_reference)
        wd.decision_reason = reason.strip()[:255]
        wd.decided_by = actor.user_id
        wd.decided_at = timezone.now()
        _wd_move(wd, WithdrawalStatus.REJECTED, actor.user_id, wd.decision_reason)
        audit.record(
            "payout.withdrawal.reject",
            "withdrawal",
            str(wd.pk),
            after={"reason": wd.decision_reason, "amount": wd.amount},
        )
        _wd_event("rejected", wd, reason=wd.decision_reason)
    return wd


def approve_withdrawal(
    actor: Actor, withdrawal_id, batch_id=None, batch_name: str = ""
) -> WithdrawalRequest:
    """Finance puts the request into a draft batch (a new one when none is named). The funds stay
    held until the batch pays out."""
    _require_finance(actor)
    with transaction.atomic():
        wd = _locked_withdrawal(withdrawal_id)
        if wd.status != WithdrawalStatus.REQUESTED:
            raise ApiError("WITHDRAWAL_INVALID_STATE", 409, f"The request is {wd.status}.")
        if batch_id is None:
            batch = PayoutBatch.objects.create(
                number=_number("PB"),
                name=(batch_name.strip() or f"Withdrawals {timezone.localdate():%Y-%m-%d}")[:120],
                source="withdrawals",
                created_by=actor.user_id,
            )
            _history(actor.user_id, BatchStatus.DRAFT, "", "created for withdrawals", batch=batch)
        else:
            batch = _locked_batch(batch_id)
            if batch.status not in EDITABLE:
                raise _wrong_state(batch, "draft")
        last = (
            PayoutItem.objects.filter(batch=batch)
            .order_by("-line_no")
            .values_list("line_no", flat=True)
            .first()
        )
        item = PayoutItem.objects.create(
            batch=batch,
            line_no=(last or 0) + 1,
            payee_name=wd.account_name,
            method=wd.method,
            account_ref=wd.account_ref,
            amount=wd.amount,
            purpose=Purpose.CUSTOMER_WITHDRAWAL,
            reference=wd.number,
            withdrawal=wd,
        )
        agg = (
            PayoutItem.objects.filter(batch=batch)
            .exclude(status="cancelled")
            .aggregate(total=Sum("amount"))
        )
        batch.total_amount = agg["total"] or Decimal("0.00")
        batch.item_count = (
            PayoutItem.objects.filter(batch=batch).exclude(status="cancelled").count()
        )
        batch.save_with_version(batch.version)
        _history(actor.user_id, "pending", "", f"withdrawal {wd.number}", batch=batch, item=item)
        wd.decided_by = actor.user_id
        wd.decided_at = timezone.now()
        _wd_move(wd, WithdrawalStatus.APPROVED, actor.user_id, f"batch {batch.number}")
        audit.record(
            "payout.withdrawal.approve",
            "withdrawal",
            str(wd.pk),
            after={"batch": batch.number, "amount": wd.amount},
        )
        _wd_event("approved", wd, batch_number=batch.number)
    return wd


def _withdrawal_back_to_queue(actor_id, withdrawal_id, reason: str) -> None:
    wd = _locked_withdrawal(withdrawal_id)
    if wd.status == WithdrawalStatus.APPROVED:
        _wd_move(wd, WithdrawalStatus.REQUESTED, actor_id, f"batch cancelled: {reason}")


def _withdrawal_paid(actor_id, withdrawal_id, txn_ref: str, paid_at) -> None:
    wd = _locked_withdrawal(withdrawal_id)
    wallet.capture(wd.hold_reference, "withdrawal")
    wd.paid_at = paid_at
    wd.txn_ref = txn_ref
    _wd_move(wd, WithdrawalStatus.PAID, actor_id, txn_ref)
    _wd_event("paid", wd, txn_ref=txn_ref)


def _withdrawal_failed(actor_id, withdrawal_id, reason: str) -> None:
    wd = _locked_withdrawal(withdrawal_id)
    wallet.release(wd.hold_reference)
    wd.decision_reason = reason[:255]
    _wd_move(wd, WithdrawalStatus.FAILED, actor_id, reason)
    _wd_event("failed", wd, reason=reason[:255])


# ---------------------------------------------------------------- exchange rates


def set_exchange_rate(
    actor: Actor,
    currency: str,
    rate: Decimal,
    effective_from: datetime | None = None,
    source_note: str = "",
    confirm_large_change: bool = False,
) -> ExchangeRate:
    """Add a rate (BDT per 1 unit of `currency`). History is never edited. A move of more than
    50% from the current rate needs `confirm_large_change` (typo guard)."""
    _require_finance(actor)
    currency = currency.strip().upper()
    if len(currency) != 3 or not currency.isalpha() or currency == "BDT":
        raise ApiError("VALIDATION_ERROR", 400, "Use a 3-letter currency other than BDT.")
    if rate <= 0 or rate >= Decimal("1000000"):
        raise ApiError("VALIDATION_ERROR", 400, "The rate must be positive.")
    when = effective_from or timezone.now()
    with transaction.atomic():
        if ExchangeRate.objects.filter(currency=currency, effective_from=when).exists():
            raise ApiError("FX_RATE_EXISTS", 409, "A rate already exists for that moment.")
        current = (
            ExchangeRate.objects.filter(currency=currency, effective_from__lte=timezone.now())
            .order_by("-effective_from")
            .first()
        )
        if current is not None and not confirm_large_change:
            if abs(rate - current.rate) / current.rate > FX_LARGE_CHANGE:
                raise ApiError(
                    "FX_RATE_LARGE_CHANGE",
                    409,
                    "The rate differs from the current one by more than 50%; confirm to save.",
                    {"current_rate": str(current.rate)},
                )
        row = ExchangeRate.objects.create(
            currency=currency,
            rate=rate,
            effective_from=when,
            source_note=source_note.strip()[:255],
            created_by=actor.user_id,
        )
        audit.record(
            "fx.rate.set",
            "exchange_rate",
            str(row.pk),
            after={"currency": currency, "rate": rate, "effective_from": when.isoformat()},
        )
    return row
