"""Reads for the inventory module. Every API-facing selector takes an `Actor`.

Scope (spec §5.2): `manager`, `admin`, `finance` and `support` read every store; `warehouse` and
`cashier` read only `actor.store_ids`. Writes: `manager`/`admin` anywhere, `warehouse` within its
stores. Anything outside the caller's scope is reported as not found (404), never 403.
"""

import uuid
from collections.abc import Iterable

from django.db.models import F, Prefetch, Q, QuerySet

from apps.inventory.models import (
    StockCount,
    StockCountLine,
    StockLevel,
    StockMovement,
    StockTransfer,
    StockTransferLine,
    Store,
)
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError

GLOBAL_READ_ROLES = ("manager", "admin", "finance", "support")
SCOPED_READ_ROLES = ("warehouse", "cashier")
READ_ROLES = GLOBAL_READ_ROLES + SCOPED_READ_ROLES
GLOBAL_WRITE_ROLES = ("manager", "admin")
SCOPED_WRITE_ROLES = ("warehouse",)
WRITE_ROLES = GLOBAL_WRITE_ROLES + SCOPED_WRITE_ROLES
COST_ROLES = ("admin", "manager", "finance")  # may send and see unit costs


class StoreNotFound(ApiError):
    def __init__(self, detail: str = "Store not found.") -> None:
        super().__init__("STORE_NOT_FOUND", 404, detail)


class TransferNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("TRANSFER_NOT_FOUND", 404, "Transfer not found.")


class CountNotFound(ApiError):
    def __init__(self, detail: str = "Stock count not found.") -> None:
        super().__init__("COUNT_NOT_FOUND", 404, detail)


def _uuid_or_none(value) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


# --- scope ------------------------------------------------------------------------------------


def read_scope(actor: Actor) -> frozenset[uuid.UUID] | None:
    """Store ids the actor may read; None means every store."""
    if actor.has_role(*GLOBAL_READ_ROLES):
        return None
    if actor.has_role(*SCOPED_READ_ROLES):
        return actor.store_ids
    return frozenset()


def write_scope(actor: Actor) -> frozenset[uuid.UUID] | None:
    """Store ids the actor may change stock in; None means every store."""
    if actor.has_role(*GLOBAL_WRITE_ROLES):
        return None
    if actor.has_role(*SCOPED_WRITE_ROLES):
        return actor.store_ids
    return frozenset()


def _in(scope: frozenset | None, store_id) -> bool:
    return scope is None or store_id in scope


def _scoped(queryset: QuerySet, scope: frozenset | None, field: str = "store_id") -> QuerySet:
    return queryset if scope is None else queryset.filter(**{f"{field}__in": scope})


# --- stores -----------------------------------------------------------------------------------


def active_store(store_id, *, allow_inactive: bool = False) -> Store:
    """Unscoped lookup used by the domain services."""
    pk = _uuid_or_none(store_id)
    store = Store.objects.filter(pk=pk).first() if pk else None
    if store is None or (not store.is_active and not allow_inactive):
        raise StoreNotFound()
    return store


def list_stores(
    actor: Actor, *, include_inactive: bool = False, kind: str | None = None, search: str = ""
) -> QuerySet:
    queryset = _scoped(Store.objects.all(), read_scope(actor), "pk")
    if not include_inactive:
        queryset = queryset.filter(is_active=True)
    if kind:
        queryset = queryset.filter(kind=kind)
    if search:
        queryset = queryset.filter(Q(name__icontains=search) | Q(code__icontains=search))
    return queryset


def get_store(actor: Actor, store_id) -> Store:
    pk = _uuid_or_none(store_id)
    if pk is None or not _in(read_scope(actor), pk):
        raise StoreNotFound()
    store = Store.objects.filter(pk=pk).first()
    if store is None:
        raise StoreNotFound()
    return store


def writable_store(actor: Actor, store_id) -> Store:
    """An active store the actor may change stock in; 404 otherwise."""
    pk = _uuid_or_none(store_id)
    if pk is None or not _in(write_scope(actor), pk):
        raise StoreNotFound()
    return active_store(pk)


def can_write(actor: Actor, store_id) -> bool:
    return _in(write_scope(actor), store_id)


# --- levels and movements ---------------------------------------------------------------------


def list_levels(
    actor: Actor,
    *,
    store_ids: Iterable[uuid.UUID] = (),
    variant_ids: Iterable[uuid.UUID] | None = None,
    low_stock: int | None = None,
) -> QuerySet:
    queryset = _scoped(
        StockLevel.objects.select_related("store").annotate(
            available_units=F("on_hand") - F("reserved")
        ),
        read_scope(actor),
    )
    if stores := list(store_ids):
        queryset = queryset.filter(store_id__in=stores)
    if variant_ids is not None:
        queryset = queryset.filter(variant_id__in=list(variant_ids))
    if low_stock is not None:
        queryset = queryset.filter(available_units__lte=low_stock)
    return queryset


def list_movements(
    actor: Actor,
    *,
    store_ids: Iterable[uuid.UUID] = (),
    variant_ids: Iterable[uuid.UUID] = (),
    types: Iterable[str] = (),
    reference_id: uuid.UUID | None = None,
) -> QuerySet:
    queryset = _scoped(StockMovement.objects.select_related("store"), read_scope(actor))
    if stores := list(store_ids):
        queryset = queryset.filter(store_id__in=stores)
    if variants := list(variant_ids):
        queryset = queryset.filter(variant_id__in=variants)
    if kinds := list(types):
        queryset = queryset.filter(type__in=kinds)
    if reference_id is not None:
        queryset = queryset.filter(reference_id=reference_id)
    return queryset


# --- transfers --------------------------------------------------------------------------------


def _transfers() -> QuerySet:
    return StockTransfer.objects.select_related("from_store", "to_store").prefetch_related(
        Prefetch("lines", queryset=StockTransferLine.objects.order_by("variant_id"))
    )


def _visible_transfers(actor: Actor) -> QuerySet:
    scope = read_scope(actor)
    queryset = _transfers()
    if scope is not None:
        queryset = queryset.filter(Q(from_store_id__in=scope) | Q(to_store_id__in=scope))
    return queryset


def list_transfers(
    actor: Actor, *, statuses: Iterable[str] = (), store_ids: Iterable[uuid.UUID] = ()
) -> QuerySet:
    queryset = _visible_transfers(actor)
    if kinds := list(statuses):
        queryset = queryset.filter(status__in=kinds)
    if stores := list(store_ids):
        queryset = queryset.filter(Q(from_store_id__in=stores) | Q(to_store_id__in=stores))
    return queryset


def get_transfer(actor: Actor, transfer_id) -> StockTransfer:
    pk = _uuid_or_none(transfer_id)
    transfer = _visible_transfers(actor).filter(pk=pk).first() if pk else None
    if transfer is None:
        raise TransferNotFound()
    return transfer


# --- counts -----------------------------------------------------------------------------------


def _counts() -> QuerySet:
    return StockCount.objects.select_related("store").prefetch_related(
        Prefetch("lines", queryset=StockCountLine.objects.order_by("variant_id"))
    )


def list_counts(
    actor: Actor, *, statuses: Iterable[str] = (), store_ids: Iterable[uuid.UUID] = ()
) -> QuerySet:
    queryset = _scoped(_counts(), read_scope(actor))
    if kinds := list(statuses):
        queryset = queryset.filter(status__in=kinds)
    if stores := list(store_ids):
        queryset = queryset.filter(store_id__in=stores)
    return queryset


def get_count(actor: Actor, count_id) -> StockCount:
    pk = _uuid_or_none(count_id)
    count = _scoped(_counts(), read_scope(actor)).filter(pk=pk).first() if pk else None
    if count is None:
        raise CountNotFound()
    return count
