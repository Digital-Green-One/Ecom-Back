"""Reads for the inventory module."""

import uuid

from apps.inventory.models import Store
from apps.kernel.errors import ApiError


class StoreNotFound(ApiError):
    def __init__(self, detail: str = "Store not found.") -> None:
        super().__init__("STORE_NOT_FOUND", 404, detail)


def _uuid_or_none(value) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def active_store(store_id, *, allow_inactive: bool = False) -> Store:
    pk = _uuid_or_none(store_id)
    store = Store.objects.filter(pk=pk).first() if pk else None
    if store is None or (not store.is_active and not allow_inactive):
        raise StoreNotFound()
    return store
