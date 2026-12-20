"""Goods receipts and manual adjustments (each a ledger movement)."""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal

from django.db import transaction

from apps.catalog import contracts as catalog
from apps.inventory import costing, ledger
from apps.inventory.models import MovementType
from apps.inventory.reservations import normalize_lines
from apps.inventory.selectors import StoreNotFound, active_store
from apps.kernel.errors import ApiError

RECEIPT_REFERENCE = "receipt"


class VariantNotFound(ApiError):
    def __init__(self, variant_ids: Iterable[uuid.UUID]) -> None:
        ids = sorted(str(v) for v in variant_ids)
        super().__init__(
            "VARIANT_NOT_FOUND",
            404,
            "Unknown or inactive variant(s): " + ", ".join(ids),
            extra={"variant_ids": ids},
        )


class ReasonRequired(ApiError):
    def __init__(self) -> None:
        super().__init__("REASON_REQUIRED", 400, "A non-empty reason is required.")


def require_variants(variant_ids: Iterable[uuid.UUID], *, active_only: bool = True) -> None:
    """Raise `VARIANT_NOT_FOUND` unless every id is a known (and, by default, active) variant."""
    ids = set(variant_ids)
    known = catalog.get_variants(ids)
    missing = {v for v in ids if v not in known or (active_only and not known[v].is_active)}
    if missing:
        raise VariantNotFound(missing)


def receive_stock(
    store_id,
    lines: Sequence[tuple[uuid.UUID, int]],
    *,
    reference: str = "",
    actor_id=None,
    unit_costs: Mapping[uuid.UUID, Decimal] | None = None,
) -> list:
    """Book received goods into `store_id`; one `receipt` movement per (merged) line.

    `unit_costs` (variant -> cost of one unit, optional per variant) feeds the running average.
    """
    unit_costs = unit_costs or {}
    wanted = normalize_lines(lines)
    with transaction.atomic():
        store = active_store(store_id)
        require_variants(wanted)
        receipt_id = uuid.uuid4()
        levels = ledger.lock_levels([(store.pk, v) for v in wanted])
        movements = []
        for v in sorted(wanted, key=str):
            cost = unit_costs.get(v)
            avg = costing.apply_receipt(v, wanted[v], cost) if cost is not None else None
            movements.append(
                ledger.apply_locked(
                    levels[(store.pk, v)],
                    wanted[v],
                    MovementType.RECEIPT,
                    reference_type=RECEIPT_REFERENCE,
                    reference_id=receipt_id,
                    reason=reference[:255],
                    actor_id=actor_id,
                    unit_cost=None if cost is None else Decimal(cost).quantize(Decimal("0.01")),
                    avg_cost_after=avg,
                )
            )
        return movements


def adjust_stock(store_id, variant_id, delta: int, reason: str, actor_id=None):
    """Signed manual correction with a mandatory reason; may not go below zero or `reserved`."""
    if not isinstance(reason, str) or not reason.strip():
        raise ReasonRequired()
    if not isinstance(delta, int) or isinstance(delta, bool) or delta == 0:
        raise ledger.InvalidQuantity("delta must be a non-zero integer.")
    variant_id = variant_id if isinstance(variant_id, uuid.UUID) else uuid.UUID(str(variant_id))
    with transaction.atomic():
        store = active_store(store_id, allow_inactive=delta < 0)
        require_variants([variant_id], active_only=False)
        return ledger.apply_movement(
            store.pk,
            variant_id,
            delta,
            MovementType.ADJUSTMENT,
            reference_type="adjustment",
            reason=reason.strip()[:255],
            actor_id=actor_id,
        )


__all__ = ["StoreNotFound", "VariantNotFound", "adjust_stock", "receive_stock", "require_variants"]
