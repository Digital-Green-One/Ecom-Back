import uuid

import pytest
from django.db import IntegrityError, connection, transaction

from apps.inventory import ledger
from apps.inventory.models import StockLevel, StockMovement

pytestmark = pytest.mark.django_db


def _movement(store):
    return ledger.apply_movement(store.pk, uuid.uuid4(), 5, "receipt")


def test_movement_update_is_forbidden(store):
    movement = _movement(store)
    with pytest.raises(Exception, match="append-only"), transaction.atomic():
        StockMovement.objects.filter(pk=movement.pk).update(qty=7)
    with pytest.raises(Exception, match="append-only"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("UPDATE inventory_stockmovement SET reason = 'x'")


def test_movement_delete_is_forbidden(store):
    movement = _movement(store)
    with pytest.raises(Exception, match="append-only"), transaction.atomic():
        StockMovement.objects.filter(pk=movement.pk).delete()
    assert StockMovement.objects.filter(pk=movement.pk).exists()


@pytest.mark.parametrize(
    ("on_hand", "reserved"), [(-1, 0), (0, -1), (2, 3)], ids=["neg-on-hand", "neg-res", "res>oh"]
)
def test_level_check_constraints(store, on_hand, reserved):
    with pytest.raises(IntegrityError), transaction.atomic():
        StockLevel.objects.create(
            store=store, variant_id=uuid.uuid4(), on_hand=on_hand, reserved=reserved
        )


def test_level_is_unique_per_variant_and_store(store):
    variant = uuid.uuid4()
    StockLevel.objects.create(store=store, variant_id=variant)
    with pytest.raises(IntegrityError), transaction.atomic():
        StockLevel.objects.create(store=store, variant_id=variant)


def test_zero_qty_movement_rejected_by_db(store):
    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovement.objects.create(store=store, variant_id=uuid.uuid4(), qty=0, type="receipt")
