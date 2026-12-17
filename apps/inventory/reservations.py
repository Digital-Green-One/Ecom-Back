"""All-or-nothing reservations against `StockLevel.reserved` (no movement until commit).

Lock order, everywhere: Reservation rows (by id) first, then levels in sorted
`(store_id, variant_id)` order. `expire_reservations` skips rows another transaction holds
(`skip_locked`), so a commit in flight always wins over the sweeper; both re-check `status`
after taking the lock.

An `order_ref` is single-use: once its reservations were released, expired or committed,
`reserve` with the same ref is rejected (`RESERVATION_NOT_ACTIVE`); callers retry with a new ref.
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.inventory import ledger
from apps.inventory.models import MovementType, Reservation, StockLevel, StockMovement, Store
from apps.kernel.errors import ApiError

DEFAULT_TTL = timedelta(minutes=15)
EXPIRE_BATCH = 500
ORDER_REFERENCE = "order"


class InvalidLines(ApiError):
    def __init__(self, detail: str) -> None:
        super().__init__("INVALID_LINES", 400, detail)


class ReservationNotFound(ApiError):
    def __init__(self, detail: str = "No reservation exists for this order.") -> None:
        super().__init__("RESERVATION_NOT_FOUND", 404, detail)


class ReservationNotActive(ApiError):
    def __init__(self, detail: str = "The reservation is no longer active.") -> None:
        super().__init__("RESERVATION_NOT_ACTIVE", 409, detail)


class ReservationConflict(ApiError):
    def __init__(self, detail: str = "This order already holds different reservations.") -> None:
        super().__init__("RESERVATION_CONFLICT", 409, detail)


class ReturnExceedsSale(ApiError):
    def __init__(self, shortages: list[dict]) -> None:
        super().__init__(
            "RETURN_EXCEEDS_SALE",
            409,
            "More units returned than were sold for this order.",
            extra={
                "lines": [
                    {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in s.items()}
                    for s in shortages
                ]
            },
        )


def normalize_lines(lines: Sequence[tuple]) -> dict[uuid.UUID, int]:
    """Validate `(variant_id, qty)` pairs and merge duplicates; qty must be a positive int."""
    merged: dict[uuid.UUID, int] = defaultdict(int)
    if not lines:
        raise InvalidLines("At least one line is required.")
    for line in lines:
        try:
            variant, qty = line
            variant = variant if isinstance(variant, uuid.UUID) else uuid.UUID(str(variant))
        except (TypeError, ValueError):
            raise InvalidLines(f"Invalid line {line!r}.") from None
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            raise InvalidLines(f"Quantity for {variant} must be a positive integer.")
        merged[variant] += qty
    return dict(merged)


def _as_uuid(value) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _locked_rows(order_ref: uuid.UUID) -> list[Reservation]:
    return list(Reservation.objects.select_for_update().filter(order_ref=order_ref).order_by("id"))


def _sorted(rows: list[Reservation]) -> list[Reservation]:
    return sorted(rows, key=lambda r: (str(r.store_id), str(r.variant_id)))


def reserve(
    order_ref,
    lines: Sequence[tuple[uuid.UUID, int]],
    store_ids: Sequence[uuid.UUID],
    ttl: timedelta | None = None,
) -> list[Reservation]:
    """Reserve every line or nothing. Each line comes from the first store (in `store_ids`
    order) with enough available units; a line is never split across stores.

    Shortage -> `STOCK_UNAVAILABLE` with `shortages=[{variant_id, requested, available}]`
    (`available` is the most any single candidate store could supply). Repeating the call with
    the same `order_ref` and lines returns the existing active reservations.
    """
    order_ref = _as_uuid(order_ref)
    wanted = normalize_lines(lines)
    requested_stores = list(dict.fromkeys(_as_uuid(s) for s in store_ids))
    if not requested_stores:
        raise InvalidLines("At least one store is required.")
    # Unlocked pre-filter: inactive stores supply nothing (a FOR UPDATE join would lock Store).
    active = set(
        Store.objects.filter(pk__in=requested_stores, is_active=True).values_list("pk", flat=True)
    )
    stores = [s for s in requested_stores if s in active]
    expires_at = timezone.now() + (DEFAULT_TTL if ttl is None else ttl)
    with transaction.atomic():
        existing = _locked_rows(order_ref)
        if existing:
            return _existing(existing, wanted)
        levels = {
            (level.store_id, level.variant_id): level
            for level in StockLevel.objects.select_for_update()
            .filter(store_id__in=stores, variant_id__in=list(wanted))
            .order_by("store_id", "variant_id")
        }
        allocations, shortages = [], []
        for variant in sorted(wanted, key=str):
            qty = wanted[variant]
            candidates = [levels[(s, variant)] for s in stores if (s, variant) in levels]
            chosen = next((lv for lv in candidates if lv.available >= qty), None)
            if chosen is None:
                best = max((lv.available for lv in candidates), default=0)
                shortages.append({"variant_id": variant, "requested": qty, "available": best})
            else:
                allocations.append((chosen, qty))
        if shortages:
            raise ledger.StockUnavailable(shortages)
        created = []
        for level, qty in allocations:
            ledger.change_level(level, reserved_delta=qty)
            try:
                with transaction.atomic():
                    created.append(
                        Reservation.objects.create(
                            order_ref=order_ref,
                            variant_id=level.variant_id,
                            store_id=level.store_id,
                            qty=qty,
                            expires_at=expires_at,
                        )
                    )
            except IntegrityError:
                # A concurrent reserve for the same order won; re-query to classify.
                if not Reservation.objects.filter(
                    order_ref=order_ref, variant_id=level.variant_id, store_id=level.store_id
                ).exists():
                    raise
                raise ReservationConflict("A concurrent reservation for this order won.") from None
        return _sorted(created)


def _existing(rows: list[Reservation], wanted: dict[uuid.UUID, int]) -> list[Reservation]:
    if any(r.status != Reservation.Status.ACTIVE for r in rows):
        raise ReservationNotActive("This order's reservations were already settled.")
    held: dict[uuid.UUID, int] = defaultdict(int)
    for r in rows:
        held[r.variant_id] += r.qty
    if dict(held) != wanted:
        raise ReservationConflict()
    return _sorted(rows)


def _lock_levels_for(rows: list[Reservation]) -> dict:
    return ledger.lock_levels([(r.store_id, r.variant_id) for r in rows], create=False)


def commit_reservation(order_ref, now: datetime | None = None) -> list[StockMovement]:
    """Turn active reservations into `sale` movements (on_hand and reserved both drop).

    A second call returns `[]`. Released, expired or past-TTL reservations raise
    `RESERVATION_NOT_ACTIVE`; an unknown order raises `RESERVATION_NOT_FOUND`.
    """
    order_ref = _as_uuid(order_ref)
    now = now or timezone.now()
    with transaction.atomic():
        rows = _locked_rows(order_ref)
        if not rows:
            raise ReservationNotFound()
        if all(r.status == Reservation.Status.COMMITTED for r in rows):
            return []
        if any(r.status != Reservation.Status.ACTIVE for r in rows):
            raise ReservationNotActive()
        if any(r.expires_at <= now for r in rows):
            raise ReservationNotActive("The reservation has expired.")
        levels = _lock_levels_for(rows)
        movements = [
            ledger.apply_locked(
                levels[(r.store_id, r.variant_id)],
                -r.qty,
                MovementType.SALE,
                reference_type=ORDER_REFERENCE,
                reference_id=order_ref,
                reserved_delta=-r.qty,
            )
            for r in _sorted(rows)
        ]
        Reservation.objects.filter(pk__in=[r.pk for r in rows]).update(
            status=Reservation.Status.COMMITTED, updated_at=now
        )
        return movements


def _free(rows: list[Reservation], status: str) -> None:
    levels = _lock_levels_for(rows)
    for r in _sorted(rows):
        ledger.change_level(levels[(r.store_id, r.variant_id)], reserved_delta=-r.qty)
    Reservation.objects.filter(pk__in=[r.pk for r in rows]).update(
        status=status, updated_at=timezone.now()
    )


def release_reservation(order_ref) -> int:
    """Release the order's active reservations; returns how many lines were released.

    Releasing after a commit raises `RESERVATION_NOT_ACTIVE`; releasing twice returns 0.
    """
    order_ref = _as_uuid(order_ref)
    with transaction.atomic():
        rows = _locked_rows(order_ref)
        if any(r.status == Reservation.Status.COMMITTED for r in rows):
            raise ReservationNotActive("The reservation was already committed.")
        active = [r for r in rows if r.status == Reservation.Status.ACTIVE]
        if active:
            _free(active, Reservation.Status.RELEASED)
        return len(active)


def expire_reservations(now: datetime | None = None) -> int:
    """Expire active reservations whose `expires_at <= now`; returns how many lines expired."""
    now = now or timezone.now()
    total = 0
    while True:
        with transaction.atomic():
            rows = list(
                Reservation.objects.select_for_update(skip_locked=True)
                .filter(status=Reservation.Status.ACTIVE, expires_at__lte=now)
                .order_by("id")[:EXPIRE_BATCH]
            )
            if rows:
                _free(rows, Reservation.Status.EXPIRED)
        total += len(rows)
        if len(rows) < EXPIRE_BATCH:
            return total


def restock_return(order_ref, lines: Sequence[tuple[uuid.UUID, int]], store_id) -> list:
    """Put returned units back on hand at `store_id` (`return` movements).

    The total returned per variant may not exceed what the order committed (`RETURN_EXCEEDS_SALE`).
    """
    order_ref, store_id = _as_uuid(order_ref), _as_uuid(store_id)
    wanted = normalize_lines(lines)
    with transaction.atomic():
        sold: dict[uuid.UUID, int] = defaultdict(int)
        for r in _locked_rows(order_ref):  # the lock serialises concurrent returns
            if r.status == Reservation.Status.COMMITTED:
                sold[r.variant_id] += r.qty
        returned = {
            row["variant_id"]: row["total"]
            for row in StockMovement.objects.filter(
                reference_id=order_ref, type=MovementType.RETURN, variant_id__in=list(wanted)
            )
            .values("variant_id")
            .annotate(total=Sum("qty"))
        }
        over = [
            {"variant_id": v, "requested": q, "returnable": sold[v] - returned.get(v, 0)}
            for v, q in wanted.items()
            if returned.get(v, 0) + q > sold[v]
        ]
        if over:
            raise ReturnExceedsSale(over)
        levels = ledger.lock_levels([(store_id, v) for v in wanted])
        return [
            ledger.apply_locked(
                levels[(store_id, v)],
                wanted[v],
                MovementType.RETURN,
                reference_type=ORDER_REFERENCE,
                reference_id=order_ref,
            )
            for v in sorted(wanted, key=str)
        ]
