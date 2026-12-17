"""Store-to-store transfers with an explicit in-transit state.

draft -> in_transit (dispatch: `transfer_out` at the source) -> received (all shipped units
arrived: `transfer_in` at the destination). Partial receipts keep the transfer in transit.
`cancel` is allowed for a draft, or in transit before any receipt (units go back to the source
with `transfer_in`, exactly once). `close` ends an in-transit transfer and writes off whatever is
still in transit: it books it in at the destination (`transfer_in`) and immediately out again
(`adjustment`, with the close reason), so the loss is explicit in the destination's ledger and
`on_hand == SUM(movements)` holds everywhere. Conservation:
SUM(levels) + in_transit + written_off is constant across every transition.
"""

import uuid
from collections.abc import Sequence

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.inventory import ledger
from apps.inventory.models import MovementType, StockTransfer, StockTransferLine
from apps.inventory.receiving import ReasonRequired, require_variants
from apps.inventory.reservations import normalize_lines
from apps.inventory.selectors import active_store
from apps.kernel.errors import ApiError

REFERENCE_TYPE = "transfer"
MAX_REFERENCE_ATTEMPTS = 5
Status = StockTransfer.Status


class TransferNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("TRANSFER_NOT_FOUND", 404, "Transfer not found.")


class TransferNotCancellable(ApiError):
    def __init__(
        self, detail: str = "Only drafts or unreceived transfers can be cancelled."
    ) -> None:
        super().__init__("TRANSFER_NOT_CANCELLABLE", 409, detail)


class TransferStateError(ApiError):
    def __init__(self, detail: str) -> None:
        super().__init__("TRANSFER_INVALID_STATE", 409, detail)


class TransferOverReceipt(ApiError):
    def __init__(self, detail: str) -> None:
        super().__init__("TRANSFER_OVER_RECEIPT", 409, detail)


class SameStore(ApiError):
    def __init__(self) -> None:
        super().__init__("TRANSFER_SAME_STORE", 400, "Source and destination must differ.")


def _new_reference() -> str:
    return "TR-" + uuid.uuid4().hex[:10].upper()


def create_transfer(
    from_store_id, to_store_id, lines: Sequence[tuple[uuid.UUID, int]], *, note="", actor_id=None
) -> StockTransfer:
    wanted = normalize_lines(lines)
    with transaction.atomic():
        source, destination = active_store(from_store_id), active_store(to_store_id)
        if source.pk == destination.pk:
            raise SameStore()
        require_variants(wanted)
        for _ in range(MAX_REFERENCE_ATTEMPTS):
            reference = _new_reference()
            try:
                with transaction.atomic():
                    transfer = StockTransfer.objects.create(
                        reference=reference,
                        from_store=source,
                        to_store=destination,
                        note=note[:255],
                        created_by=actor_id,
                    )
                break
            except IntegrityError:
                if not StockTransfer.objects.filter(reference=reference).exists():
                    raise
        else:
            raise ApiError("TRANSFER_REFERENCE_CONFLICT", 409, "Could not allocate a reference.")
        StockTransferLine.objects.bulk_create(
            StockTransferLine(transfer=transfer, variant_id=v, qty_requested=q)
            for v, q in sorted(wanted.items(), key=lambda item: str(item[0]))
        )
    return transfer


def _lock(transfer_id) -> StockTransfer:
    try:
        pk = transfer_id if isinstance(transfer_id, uuid.UUID) else uuid.UUID(str(transfer_id))
    except ValueError:
        raise TransferNotFound() from None
    transfer = StockTransfer.objects.select_for_update().filter(pk=pk).first()
    if transfer is None:
        raise TransferNotFound()
    return transfer


def _lines(transfer: StockTransfer) -> list[StockTransferLine]:
    return list(transfer.lines.order_by("variant_id"))


def _move(transfer, store_id, items: list[tuple[uuid.UUID, int]], type_, actor_id, reason=""):
    levels = ledger.lock_levels([(store_id, v) for v, _ in items], create=type_ != "transfer_out")
    movements = []
    for variant, qty in sorted(items, key=lambda item: str(item[0])):
        level = levels.get((store_id, variant))
        if level is None:  # nothing on hand at the source
            raise ledger.StockUnavailable(
                [{"variant_id": variant, "store_id": store_id, "requested": qty, "available": 0}]
            )
        signed = -qty if type_ in (MovementType.TRANSFER_OUT, MovementType.ADJUSTMENT) else qty
        movements.append(
            ledger.apply_locked(
                level,
                signed,
                type_,
                reference_type=REFERENCE_TYPE,
                reference_id=transfer.pk,
                reason=reason or transfer.reference,
                actor_id=actor_id,
            )
        )
    return movements


def dispatch(transfer_id, *, actor_id=None) -> StockTransfer:
    """Ship every requested unit (all-or-nothing; `STOCK_UNAVAILABLE` lists the shortages)."""
    with transaction.atomic():
        transfer = _lock(transfer_id)
        if transfer.status != Status.DRAFT:
            raise TransferStateError("Only a draft transfer can be dispatched.")
        lines = _lines(transfer)
        levels = ledger.lock_levels(
            [(transfer.from_store_id, line.variant_id) for line in lines], create=False
        )
        shortages = []
        for line in lines:
            level = levels.get((transfer.from_store_id, line.variant_id))
            available = level.available if level else 0
            if available < line.qty_requested:
                shortages.append(
                    {
                        "variant_id": line.variant_id,
                        "requested": line.qty_requested,
                        "available": available,
                    }
                )
        if shortages:
            raise ledger.StockUnavailable(shortages)
        _move(
            transfer,
            transfer.from_store_id,
            [(line.variant_id, line.qty_requested) for line in lines],
            MovementType.TRANSFER_OUT,
            actor_id,
        )
        for line in lines:
            line.qty_shipped = line.qty_requested
        StockTransferLine.objects.bulk_update(lines, ["qty_shipped", "updated_at"])
        transfer.status, transfer.dispatched_at = Status.IN_TRANSIT, timezone.now()
        transfer.save(update_fields=["status", "dispatched_at", "updated_at"])
    return transfer


def receive(transfer_id, received: dict, *, actor_id=None) -> StockTransfer:
    """Book `{variant_id: qty}` in at the destination; partial receipts are allowed."""
    wanted = normalize_lines(list(received.items()))
    with transaction.atomic():
        transfer = _lock(transfer_id)
        if transfer.status != Status.IN_TRANSIT:
            raise TransferStateError("Only an in-transit transfer can be received.")
        lines = {line.variant_id: line for line in _lines(transfer)}
        unknown = set(wanted) - set(lines)
        if unknown:
            raise TransferOverReceipt(f"Not on this transfer: {sorted(map(str, unknown))}.")
        for variant, qty in wanted.items():
            line = lines[variant]
            if line.qty_received + qty > line.qty_shipped:
                raise TransferOverReceipt(
                    f"{variant}: receiving {qty} would exceed the {line.qty_shipped} shipped "
                    f"({line.qty_received} already received)."
                )
        _move(
            transfer, transfer.to_store_id, list(wanted.items()), MovementType.TRANSFER_IN, actor_id
        )
        for variant, qty in wanted.items():
            lines[variant].qty_received += qty
        StockTransferLine.objects.bulk_update(list(lines.values()), ["qty_received", "updated_at"])
        if all(line.qty_received == line.qty_shipped for line in lines.values()):
            transfer.status, transfer.completed_at = Status.RECEIVED, timezone.now()
            transfer.save(update_fields=["status", "completed_at", "updated_at"])
    return transfer


def cancel(transfer_id, *, actor_id=None) -> StockTransfer:
    with transaction.atomic():
        transfer = _lock(transfer_id)
        lines = _lines(transfer)
        if transfer.status == Status.IN_TRANSIT:
            if any(line.qty_received for line in lines):
                raise TransferNotCancellable(
                    "Part of this transfer was received; close it instead."
                )
            _move(
                transfer,
                transfer.from_store_id,
                [(line.variant_id, line.qty_shipped) for line in lines],
                MovementType.TRANSFER_IN,
                actor_id,
                reason=f"{transfer.reference} cancelled",
            )
        elif transfer.status != Status.DRAFT:
            raise TransferNotCancellable()
        transfer.status, transfer.completed_at = Status.CANCELLED, timezone.now()
        transfer.save(update_fields=["status", "completed_at", "updated_at"])
    return transfer


def close(transfer_id, reason: str, *, actor_id=None) -> StockTransfer:
    """End an in-transit transfer, writing off the units still in transit (see module doc)."""
    if not isinstance(reason, str) or not reason.strip():
        raise ReasonRequired()
    reason = reason.strip()[:255]
    with transaction.atomic():
        transfer = _lock(transfer_id)
        if transfer.status != Status.IN_TRANSIT:
            raise TransferStateError("Only an in-transit transfer can be closed.")
        missing = [
            (line.variant_id, line.qty_shipped - line.qty_received)
            for line in _lines(transfer)
            if line.qty_shipped > line.qty_received
        ]
        if missing:
            _move(transfer, transfer.to_store_id, missing, MovementType.TRANSFER_IN, actor_id)
            _move(
                transfer, transfer.to_store_id, missing, MovementType.ADJUSTMENT, actor_id, reason
            )
        transfer.status, transfer.completed_at = Status.CLOSED, timezone.now()
        transfer.close_reason = reason
        transfer.save(update_fields=["status", "completed_at", "close_reason", "updated_at"])
    return transfer
