"""The stock ledger: every `on_hand` change is a `StockMovement` plus a locked level update.

Invariants (checked here under the row lock, backed by CHECK constraints):
`on_hand == SUM(movements.qty)` per (variant, store), `0 <= reserved <= on_hand`.

Locking: callers touching several levels lock them in sorted `(store_id, variant_id)` order
(`lock_levels`); a level is created on first receipt with a savepoint-guarded insert.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import F, Sum
from django.utils import timezone

from apps.audit import contracts as audit
from apps.inventory.models import Reservation, StockLevel, StockMovement
from apps.kernel.errors import ApiError
from apps.kernel.outbox import publish_event

STOCK_CHANGED = "inventory.stock.changed"
MAX_CREATE_ATTEMPTS = 3


class StockUnavailable(ApiError):
    def __init__(self, shortages: list[dict], detail: str = "Not enough stock.") -> None:
        super().__init__(
            "STOCK_UNAVAILABLE",
            409,
            detail,
            extra={"shortages": [{k: _jsonable(v) for k, v in s.items()} for s in shortages]},
        )


class InvalidQuantity(ApiError):
    def __init__(self, detail: str = "Quantity must be a non-zero integer.") -> None:
        super().__init__("INVALID_QUANTITY", 400, detail)


def _jsonable(value):
    return str(value) if isinstance(value, uuid.UUID) else value


def _as_uuid(value) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def lock_level(store_id, variant_id, *, create: bool = True) -> StockLevel | None:
    """`SELECT ... FOR UPDATE` the level, creating it (empty) when `create` and it is missing."""
    store_id, variant_id = _as_uuid(store_id), _as_uuid(variant_id)
    for _ in range(MAX_CREATE_ATTEMPTS):
        level = (
            StockLevel.objects.select_for_update()
            .filter(store_id=store_id, variant_id=variant_id)
            .first()
        )
        if level is not None or not create:
            return level
        try:
            with transaction.atomic():  # savepoint: a lost insert race must not poison the txn
                return StockLevel.objects.create(store_id=store_id, variant_id=variant_id)
        except IntegrityError:
            continue  # someone else created it (or the store is gone): re-query, outside
    raise RuntimeError(f"could not lock stock level {variant_id}@{store_id}")


def lock_levels(
    pairs: Iterable[tuple[uuid.UUID, uuid.UUID]], *, create: bool = True
) -> dict[tuple[uuid.UUID, uuid.UUID], StockLevel]:
    """Lock levels for `(store_id, variant_id)` pairs in sorted order (deadlock-free)."""
    keys = sorted(
        {(_as_uuid(s), _as_uuid(v)) for s, v in pairs}, key=lambda p: (str(p[0]), str(p[1]))
    )
    result = {}
    for store_id, variant_id in keys:
        level = lock_level(store_id, variant_id, create=create)
        if level is not None:
            result[(store_id, variant_id)] = level
    return result


def change_level(level: StockLevel, *, on_hand_delta: int = 0, reserved_delta: int = 0) -> None:
    """Apply deltas to a level the caller holds locked; raise `StockUnavailable` if invalid."""
    on_hand = level.on_hand + on_hand_delta
    reserved = level.reserved + reserved_delta
    if on_hand < 0 or reserved < 0 or reserved > on_hand:
        raise StockUnavailable(
            [
                {
                    "variant_id": level.variant_id,
                    "store_id": level.store_id,
                    "requested": max(-on_hand_delta, reserved_delta, 0),
                    "available": level.available,
                }
            ]
        )
    now = timezone.now()  # QuerySet.update() never touches auto_now fields
    StockLevel.objects.filter(pk=level.pk).update(
        on_hand=on_hand, reserved=reserved, version=F("version") + 1, updated_at=now
    )
    level.on_hand, level.reserved, level.version = on_hand, reserved, level.version + 1
    level.updated_at = now
    publish_event(
        STOCK_CHANGED,
        1,
        "stock_level",
        level.pk,
        {
            "variant_id": level.variant_id,
            "store_id": level.store_id,
            "on_hand": on_hand,
            "reserved": reserved,
        },
    )


def apply_locked(
    level: StockLevel,
    qty: int,
    type: str,
    *,
    reference_type: str = "",
    reference_id=None,
    reason: str = "",
    actor_id=None,
    reserved_delta: int = 0,
    unit_cost=None,
    avg_cost_after=None,
) -> StockMovement:
    """`apply_movement` for a level already locked by the caller (inside its transaction)."""
    if not isinstance(qty, int) or isinstance(qty, bool) or qty == 0:
        raise InvalidQuantity()
    change_level(level, on_hand_delta=qty, reserved_delta=reserved_delta)
    return StockMovement.objects.create(
        variant_id=level.variant_id,
        store_id=level.store_id,
        qty=qty,
        type=type,
        reference_type=reference_type,
        reference_id=reference_id,
        actor_id=actor_id,
        reason=reason,
        unit_cost=unit_cost,
        avg_cost_after=avg_cost_after,
    )


def apply_movement(
    store_id,
    variant_id,
    qty: int,
    type: str,
    *,
    reference_type: str = "",
    reference_id=None,
    reason: str = "",
    actor_id=None,
    reserved_delta: int = 0,
) -> StockMovement:
    """Append a movement and update the level atomically under its row lock.

    A result below zero (or below `reserved`) raises `STOCK_UNAVAILABLE` and writes nothing.
    """
    if not isinstance(qty, int) or isinstance(qty, bool) or qty == 0:
        raise InvalidQuantity()
    with transaction.atomic():
        level = lock_level(store_id, variant_id, create=qty > 0)
        if level is None:
            raise StockUnavailable(
                [
                    {
                        "variant_id": variant_id,
                        "store_id": store_id,
                        "requested": -qty,
                        "available": 0,
                    }
                ]
            )
        return apply_locked(
            level,
            qty,
            type,
            reference_type=reference_type,
            reference_id=reference_id,
            reason=reason,
            actor_id=actor_id,
            reserved_delta=reserved_delta,
        )


def _held_reservations() -> dict:
    return {
        (row["store_id"], row["variant_id"]): row["total"]
        for row in Reservation.objects.filter(status=Reservation.Status.ACTIVE)
        .values("store_id", "variant_id")
        .annotate(total=Sum("qty"))
    }


@dataclass(frozen=True)
class Mismatch:
    store_id: uuid.UUID
    variant_id: uuid.UUID
    field: str  # "on_hand" or "reserved"
    recorded: int
    expected: int


def reconcile_levels(*, record: bool = False) -> list[Mismatch]:
    """Compare every level with the ledger (`on_hand`) and active reservations (`reserved`).

    With `record=True` an audit row is written per mismatch (the nightly task does this).
    """
    ledger = {
        (row["store_id"], row["variant_id"]): row["total"]
        for row in StockMovement.objects.values("store_id", "variant_id").annotate(total=Sum("qty"))
    }
    held = _held_reservations()
    levels = {
        (row["store_id"], row["variant_id"]): row
        for row in StockLevel.objects.values("store_id", "variant_id", "on_hand", "reserved")
    }
    mismatches = []
    for key in sorted(set(ledger) | set(levels) | set(held), key=lambda k: (str(k[0]), str(k[1]))):
        row = levels.get(key, {"on_hand": 0, "reserved": 0})
        if row["on_hand"] != ledger.get(key, 0):
            mismatches.append(Mismatch(*key, "on_hand", row["on_hand"], ledger.get(key, 0)))
        if row["reserved"] != held.get(key, 0):
            mismatches.append(Mismatch(*key, "reserved", row["reserved"], held.get(key, 0)))
    if record and mismatches:
        with transaction.atomic():
            for m in mismatches:
                audit.record(
                    "inventory.level.mismatch",
                    "stock_level",
                    str(m.variant_id),
                    before={"store_id": str(m.store_id), m.field: m.recorded},
                    after={"store_id": str(m.store_id), m.field: m.expected},
                )
    return mismatches
