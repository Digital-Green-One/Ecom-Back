"""Stock counts: snapshot expected levels, record counted quantities, finalize once.

Finalizing writes one `adjustment` per line whose `counted` differs from the snapshot
`expected` (delta = counted - expected), with reason `"stock count <id>"`.
"""

import uuid
from collections.abc import Iterable

from django.db import transaction
from django.utils import timezone

from apps.inventory import ledger
from apps.inventory.models import MovementType, StockCount, StockCountLine, StockLevel
from apps.inventory.receiving import require_variants
from apps.inventory.selectors import active_store
from apps.kernel.errors import ApiError

Status = StockCount.Status


class CountNotFound(ApiError):
    def __init__(self, detail: str = "Stock count not found.") -> None:
        super().__init__("COUNT_NOT_FOUND", 404, detail)


class CountNotOpen(ApiError):
    def __init__(self) -> None:
        super().__init__("COUNT_NOT_OPEN", 409, "The stock count is no longer open.")


def _uuid(value) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def start_count(store_id, variant_ids: Iterable[uuid.UUID] | None = None, *, actor_id=None):
    """Open a count; `variant_ids=None` counts every variant with a level in the store."""
    with transaction.atomic():
        store = active_store(store_id)
        levels = {lv.variant_id: lv.on_hand for lv in StockLevel.objects.filter(store=store)}
        if variant_ids is None:
            ids = sorted(levels, key=str)
        else:
            ids = sorted({_uuid(v) for v in variant_ids}, key=str)
            require_variants(set(ids) - set(levels), active_only=False)
        count = StockCount.objects.create(store=store, created_by=actor_id)
        StockCountLine.objects.bulk_create(
            StockCountLine(count=count, variant_id=v, expected=levels.get(v, 0)) for v in ids
        )
    return count


def _lock_open(count_id) -> StockCount:
    try:
        pk = _uuid(count_id)
    except ValueError:
        raise CountNotFound() from None
    count = StockCount.objects.select_for_update().filter(pk=pk).first()
    if count is None:
        raise CountNotFound()
    if count.status != Status.OPEN:
        raise CountNotOpen()
    return count


def record_count(count_id, variant_id, counted: int) -> StockCountLine:
    if not isinstance(counted, int) or isinstance(counted, bool) or counted < 0:
        raise ledger.InvalidQuantity("counted must be a non-negative integer.")
    with transaction.atomic():
        count = _lock_open(count_id)
        line = count.lines.filter(variant_id=_uuid(variant_id)).first()
        if line is None:
            raise CountNotFound("This variant is not part of the count.")
        line.counted = counted
        line.save(update_fields=["counted", "updated_at"])
    return line


def finalize_count(count_id, *, actor_id=None) -> list:
    with transaction.atomic():
        count = _lock_open(count_id)
        lines = [
            line
            for line in count.lines.order_by("variant_id")
            if line.counted is not None and line.counted != line.expected
        ]
        levels = ledger.lock_levels([(count.store_id, line.variant_id) for line in lines])
        movements = [
            ledger.apply_locked(
                levels[(count.store_id, line.variant_id)],
                line.counted - line.expected,
                MovementType.ADJUSTMENT,
                reference_type="stock_count",
                reference_id=count.pk,
                reason=f"stock count {count.pk}",
                actor_id=actor_id,
            )
            for line in lines
        ]
        count.status, count.finalized_at = Status.FINALIZED, timezone.now()
        count.save(update_fields=["status", "finalized_at", "updated_at"])
    return movements


def cancel_count(count_id) -> StockCount:
    with transaction.atomic():
        count = _lock_open(count_id)
        count.status = Status.CANCELLED
        count.save(update_fields=["status", "updated_at"])
    return count
