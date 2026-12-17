import uuid

import pytest

from apps.inventory import receiving
from apps.inventory.models import StockLevel, StockMovement
from apps.kernel.errors import ApiError
from tests.inventory.conftest import make_store

pytestmark = pytest.mark.django_db


def test_receipt_creates_movements_and_levels(store, variants):
    a, b, _ = variants
    movements = receiving.receive_stock(store.pk, [(a, 3), (b, 2), (a, 1)], reference="PO-7")
    assert sorted(m.qty for m in movements) == [2, 4]
    assert {m.reference_id for m in movements} == {movements[0].reference_id}
    assert all(m.type == "receipt" and m.reason == "PO-7" for m in movements)
    assert StockLevel.objects.get(store=store, variant_id=a).on_hand == 4


def test_receipt_of_unknown_or_inactive_variant_is_404(store, variants):
    with pytest.raises(ApiError) as exc:
        receiving.receive_stock(store.pk, [(variants[0], 1), (uuid.uuid4(), 1)])
    assert exc.value.code == "VARIANT_NOT_FOUND" and exc.value.status == 404
    assert not StockMovement.objects.exists()
    from apps.catalog.models import ProductVariant

    ProductVariant.objects.filter(pk=variants[1]).update(is_active=False)
    with pytest.raises(ApiError, match="VARIANT_NOT_FOUND"):
        receiving.receive_stock(store.pk, [(variants[1], 1)])


def test_receipt_into_unknown_or_inactive_store_is_404(variants):
    with pytest.raises(ApiError, match="STORE_NOT_FOUND"):
        receiving.receive_stock(uuid.uuid4(), [(variants[0], 1)])
    closed = make_store(is_active=False)
    with pytest.raises(ApiError, match="STORE_NOT_FOUND"):
        receiving.receive_stock(closed.pk, [(variants[0], 1)])


@pytest.mark.parametrize("reason", ["", "   ", None])
def test_adjustment_requires_reason(store, variants, reason):
    with pytest.raises(ApiError) as exc:
        receiving.adjust_stock(store.pk, variants[0], 1, reason, uuid.uuid4())
    assert exc.value.code == "REASON_REQUIRED"


def test_adjustment(store, variants):
    actor = uuid.uuid4()
    receiving.receive_stock(store.pk, [(variants[0], 2)])
    m = receiving.adjust_stock(store.pk, variants[0], -2, " damaged ", actor)
    assert (m.type, m.qty, m.reason, m.actor_id) == ("adjustment", -2, "damaged", actor)
    with pytest.raises(ApiError, match="STOCK_UNAVAILABLE"):
        receiving.adjust_stock(store.pk, variants[0], -1, "lost", actor)
