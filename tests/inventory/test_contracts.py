import dataclasses
import uuid

import pytest

from apps.inventory import contracts, ledger
from apps.inventory.models import StockLevel
from tests.inventory.conftest import make_store

pytestmark = pytest.mark.django_db


def test_contracts_return_dataclasses(store, store2):
    v, w = uuid.uuid4(), uuid.uuid4()
    ledger.apply_movement(store.pk, v, 3, "receipt")
    ledger.apply_movement(store2.pk, v, 2, "receipt")
    order = uuid.uuid4()
    [info] = contracts.reserve(order, [(v, 2)], [store.pk])
    assert dataclasses.is_dataclass(info) and info.status == "active" and info.qty == 2
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.qty = 5
    assert contracts.get_availability([v, w]) == {v: 3, w: 0}
    assert contracts.get_availability([v], [store.pk]) == {v: 1}
    levels = contracts.get_levels([v], [store.pk, store2.pk])
    assert all(isinstance(x, contracts.StockAvailability) for x in levels)
    assert {(x.store_id, x.available) for x in levels} == {(store.pk, 1), (store2.pk, 2)}
    assert contracts.commit_reservation(order) is None
    assert StockLevel.objects.get(store=store, variant_id=v).on_hand == 1
    assert contracts.restock_return(order, [(v, 1)], store.pk) is None
    order2 = uuid.uuid4()
    contracts.reserve(order2, [(v, 1)], [store2.pk], ttl=None)
    assert contracts.release_reservation(order2) is None


def test_in_stock_variant_ids_excludes_fully_reserved_and_inactive_stores(store):
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ledger.apply_movement(store.pk, a, 1, "receipt")
    ledger.apply_movement(store.pk, b, 1, "receipt")
    contracts.reserve(uuid.uuid4(), [(b, 1)], [store.pk])
    closed = make_store(is_active=False)
    ledger.apply_movement(closed.pk, c, 1, "receipt")
    assert contracts.in_stock_variant_ids() == {a}
    assert contracts.in_stock_variant_ids([closed.pk]) == set()
    assert contracts.in_stock_variant_ids([uuid.uuid4()]) == set()
