"""Writes for the inventory module's master data (stores). Services own transaction.atomic.

Stock writes live in `ledger`, `reservations`, `receiving`, `transfers` and `counts`.
"""

from django.db import IntegrityError, transaction

from apps.audit import contracts as audit
from apps.inventory.models import Store
from apps.kernel.errors import ApiError

EDITABLE_FIELDS = ("name", "code", "kind", "address", "mobile", "is_active")


def _snapshot(store: Store) -> dict:
    return {f.attname: getattr(store, f.attname) for f in store._meta.concrete_fields}


def create_store(data: dict) -> Store:
    with transaction.atomic():
        store = Store(**{k: v for k, v in data.items() if k in EDITABLE_FIELDS})
        store.full_clean()
        try:
            with transaction.atomic():  # savepoint: classify a lost race by re-querying
                store.save(force_insert=True)
        except IntegrityError:
            taken = Store.objects.filter(code=store.code).exists() or (
                Store.objects.filter(name=store.name).exists()
            )
            if not taken:
                raise
            raise ApiError("STORE_CONFLICT", 409, "Store name or code is taken.") from None
        after = _snapshot(store)
        audit.record("inventory.store.created", "store", str(store.pk), after=after)
        audit.snapshot_revision("store", str(store.pk), store.version, after)
    return store


def update_store(store: Store, expected_version: int, changes: dict) -> Store:
    """Compare-and-set update (raises `StaleVersion`), audited with a revision snapshot."""
    with transaction.atomic():
        before = _snapshot(store)
        for key, value in changes.items():
            if key in EDITABLE_FIELDS:
                setattr(store, key, value)
        store.full_clean()
        store.save_with_version(expected_version)
        after = _snapshot(store)
        audit.record("inventory.store.updated", "store", str(store.pk), before=before, after=after)
        audit.snapshot_revision("store", str(store.pk), store.version, after)
    return store
