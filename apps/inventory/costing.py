"""Light cost tracking: ONE running weighted-average cost per variant.

This is the only file that knows HOW cost is computed. Swapping the method later (FIFO batches,
landed costs, ...) means changing `apply_receipt` and `cost_for_sale`; callers use them through
`inventory.contracts` only.

    new_avg = (units_on_hand * avg + qty * unit_cost) / (units_on_hand + qty)

Units on hand are summed over all stores before the receipt. Stock that arrived without a cost
simply carries no weight (the first costed receipt sets the average). Sales, returns, transfers
and adjustments never change the average.
"""

import uuid
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction
from django.db.models import Sum

from apps.inventory.models import StockLevel, VariantCost

CENT = Decimal("0.01")


def _lock_cost_row(variant_id: uuid.UUID) -> VariantCost | None:
    return VariantCost.objects.select_for_update().filter(variant_id=variant_id).first()


def apply_receipt(variant_id: uuid.UUID, qty: int, unit_cost: Decimal) -> Decimal:
    """Fold a receipt of `qty` units at `unit_cost` into the average; returns the new average.

    Call inside the receiving transaction, BEFORE the level changes (it reads the old on-hand).
    """
    unit_cost = Decimal(unit_cost).quantize(CENT, ROUND_HALF_UP)
    row = _lock_cost_row(variant_id)
    on_hand = StockLevel.objects.filter(variant_id=variant_id).aggregate(n=Sum("on_hand"))["n"] or 0
    if row is None:
        try:
            with transaction.atomic():
                VariantCost.objects.create(
                    variant_id=variant_id, avg_cost=unit_cost, qty_basis=on_hand + qty
                )
            return unit_cost
        except IntegrityError:  # a parallel receipt created it first
            row = _lock_cost_row(variant_id)
    basis = max(on_hand, 0)
    new_avg = ((basis * row.avg_cost + qty * unit_cost) / (basis + qty)).quantize(
        CENT, ROUND_HALF_UP
    )
    row.avg_cost, row.qty_basis = new_avg, basis + qty
    row.save(update_fields=["avg_cost", "qty_basis", "updated_at"])
    return new_avg


def cost_for_sale(variant_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Decimal]:
    """Unit cost to freeze on a sale, per variant (variants with no known cost are absent)."""
    rows = VariantCost.objects.filter(variant_id__in=list(variant_ids))
    return {r.variant_id: r.avg_cost for r in rows}


def cost_history(variant_ids: Iterable[uuid.UUID], limit: int = 200) -> list[dict]:
    """Costed receipts of the variants, newest first, in one query."""
    from apps.inventory.models import StockMovement

    rows = (
        StockMovement.objects.filter(variant_id__in=list(variant_ids), unit_cost__isnull=False)
        .order_by("-created_at", "-id")
        .values(
            "created_at", "variant_id", "qty", "unit_cost", "avg_cost_after", "reason", "actor_id"
        )[:limit]
    )
    return list(rows)
