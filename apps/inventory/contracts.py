"""Public surface of the inventory module: functions returning frozen dataclasses, never models.

Ordering (Slice 2) reserves, commits and releases stock through here; catalog asks which
variants are in stock. "available" is always `on_hand - reserved`. Availability totals and
`in_stock_variant_ids` count active stores only.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from django.db.models import F

from apps.inventory import costing, importing, reservations, seeds
from apps.inventory.models import Reservation, StockLevel, Store


@dataclass(frozen=True)
class StockAvailability:
    variant_id: uuid.UUID
    store_id: uuid.UUID
    on_hand: int
    reserved: int
    available: int


@dataclass(frozen=True)
class ReservationInfo:
    id: uuid.UUID
    order_ref: uuid.UUID
    variant_id: uuid.UUID
    store_id: uuid.UUID
    qty: int
    status: str
    expires_at: datetime


def _ids(values: Iterable) -> list[uuid.UUID]:
    return [v if isinstance(v, uuid.UUID) else uuid.UUID(str(v)) for v in values]


def get_availability(
    variant_ids: Iterable[uuid.UUID], store_ids: Iterable[uuid.UUID] | None = None
) -> dict[uuid.UUID, int]:
    """Total available units per variant across active stores (every id present, 0 if none)."""
    ids = _ids(variant_ids)
    result = dict.fromkeys(ids, 0)
    queryset = StockLevel.objects.filter(variant_id__in=ids, store__is_active=True)
    if store_ids is not None:
        queryset = queryset.filter(store_id__in=_ids(store_ids))
    for variant_id, on_hand, reserved in queryset.values_list("variant_id", "on_hand", "reserved"):
        result[variant_id] += on_hand - reserved
    return result


def get_levels(
    variant_ids: Iterable[uuid.UUID], store_ids: Iterable[uuid.UUID]
) -> list[StockAvailability]:
    """Existing levels for the given variants and stores, ordered by (store, variant)."""
    rows = StockLevel.objects.filter(
        variant_id__in=_ids(variant_ids), store_id__in=_ids(store_ids)
    ).order_by("store_id", "variant_id")
    return [
        StockAvailability(r.variant_id, r.store_id, r.on_hand, r.reserved, r.on_hand - r.reserved)
        for r in rows
    ]


def in_stock_variant_ids(store_ids: Iterable[uuid.UUID] | None = None) -> set[uuid.UUID]:
    """Variants with at least one available unit in an active store (optionally restricted)."""
    queryset = StockLevel.objects.filter(store__is_active=True, on_hand__gt=F("reserved"))
    if store_ids is not None:
        queryset = queryset.filter(store_id__in=_ids(store_ids))
    return set(queryset.values_list("variant_id", flat=True).distinct())


def online_store_ids() -> list[uuid.UUID]:
    """Active stores that fulfil online orders, warehouses first (reservation preference)."""
    rows = Store.objects.filter(is_active=True).order_by("-kind", "name")  # warehouse > shop
    return [s.pk for s in rows]


def _info(r: Reservation) -> ReservationInfo:
    return ReservationInfo(
        r.pk, r.order_ref, r.variant_id, r.store_id, r.qty, r.status, r.expires_at
    )


def reserve(
    order_ref: uuid.UUID,
    lines: Sequence[tuple[uuid.UUID, int]],
    store_ids: Sequence[uuid.UUID],
    ttl: timedelta | None = None,
) -> list[ReservationInfo]:
    """All-or-nothing; raises `STOCK_UNAVAILABLE` with `shortages`. See `reservations.reserve`."""
    return [_info(r) for r in reservations.reserve(order_ref, lines, store_ids, ttl)]


def commit_reservation(order_ref: uuid.UUID) -> None:
    """Turn the order's reservations into sales; repeating is a no-op."""
    reservations.commit_reservation(order_ref)


def release_reservation(order_ref: uuid.UUID) -> None:
    """Release the order's active reservations; raises `RESERVATION_NOT_ACTIVE` after commit."""
    reservations.release_reservation(order_ref)


def restock_return(
    order_ref: uuid.UUID, lines: Sequence[tuple[uuid.UUID, int]], store_id: uuid.UUID
) -> None:
    """Book returned units back on hand (never more than the order committed)."""
    reservations.restock_return(order_ref, lines, store_id)


# --- import (used by the importer module) -------------------------------------------------------
# Same convention as `catalog.contracts.import_catalog`: `source_id` per entity, relations as
# "<entity>:<source_pk>" keys resolved against `known` (key -> id) and the stores created in the
# same call; pure create-or-fail, the caller passes only what it has not imported yet.


@dataclass(frozen=True)
class ImportStore:
    source_id: str
    name: str
    address: str = ""
    mobile: str = ""
    is_active: bool = True


@dataclass(frozen=True)
class ImportStockLine:
    """Opening balance of one variant in one store (one `receipt` movement)."""

    source_id: str
    variant: str  # "variant:<pk>"
    store: str  # "store:<pk>"
    qty: int


@dataclass(frozen=True)
class StockImport:
    known: dict[str, uuid.UUID] = field(default_factory=dict)
    stores: tuple[ImportStore, ...] = ()
    lines: tuple[ImportStockLine, ...] = ()


@dataclass(frozen=True)
class StockImportReport:
    created: dict[str, uuid.UUID]
    skipped: list[str]
    problems: dict


def import_stock(payload: StockImport, *, apply: bool) -> StockImportReport:
    """Create stores and opening receipts (one transaction); `apply=False` writes nothing."""
    created, skipped, problems = importing.run(payload, apply=apply)
    return StockImportReport(created, skipped, problems)


def seed_inventory() -> dict[str, int]:
    """Dev-only demo stores and opening stock (idempotent); needs the catalog seeded first."""
    return seeds.seed_inventory()


def store_ids_by_code(codes: Iterable[str]) -> dict[str, uuid.UUID]:
    """Store ids keyed by store code (used by the dev seed to scope demo staff)."""
    return {s.code: s.pk for s in Store.objects.filter(code__in=list(codes))}


def stock_by_variant(
    store_ids: Iterable[uuid.UUID] | None = None,
    variant_ids: Iterable[uuid.UUID] | None = None,
) -> dict[uuid.UUID, tuple[int, int]]:
    """variant_id -> (on_hand, reserved) summed over active stores (or the given ones)."""
    from django.db.models import Sum

    rows = StockLevel.objects.filter(store__is_active=True)
    if variant_ids is not None:
        rows = rows.filter(variant_id__in=_ids(variant_ids))
    if store_ids is not None:
        rows = rows.filter(store_id__in=_ids(store_ids))
    rows = rows.values("variant_id").annotate(on_hand=Sum("on_hand"), reserved=Sum("reserved"))
    return {r["variant_id"]: (r["on_hand"], r["reserved"]) for r in rows}


def stock_by_store(
    variant_ids: Iterable[uuid.UUID], store_ids: Iterable[uuid.UUID] | None = None
) -> list[dict]:
    """Per (store, variant) levels in active stores, optionally restricted to `store_ids`:
    `{"store_id", "store_code", "store_name", "variant_id", "on_hand", "reserved"}`."""
    rows = StockLevel.objects.filter(
        variant_id__in=_ids(variant_ids), store__is_active=True
    ).select_related("store")
    if store_ids is not None:
        rows = rows.filter(store_id__in=_ids(store_ids))
    return [
        {
            "store_id": r.store_id,
            "store_code": r.store.code,
            "store_name": r.store.name,
            "variant_id": r.variant_id,
            "on_hand": r.on_hand,
            "reserved": r.reserved,
        }
        for r in rows.order_by("store__name", "variant_id")
    ]


def store_names(store_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Store id -> name (inactive stores included); unknown ids are omitted."""
    return {s.pk: s.name for s in Store.objects.filter(pk__in=_ids(store_ids))}


def seed_inventory_demo(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    """Dev-only extra stores, receipts, adjustments, transfers and counts (idempotent)."""
    return seeds.seed_inventory_demo(actors)


# --- cost (see costing.py: the only place that knows how cost is computed) ----------------------


def cost_for_sale(variant_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Decimal]:
    """Unit cost to freeze on a sale per variant; variants with unknown cost are absent."""
    return costing.cost_for_sale(_ids(variant_ids))


def cost_history(variant_ids: Iterable[uuid.UUID], limit: int = 200) -> list[dict]:
    """Costed receipts, newest first: `created_at, variant_id, qty, unit_cost, avg_cost_after,
    reason, actor_id`."""
    return costing.cost_history(_ids(variant_ids), limit)
