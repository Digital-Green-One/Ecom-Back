import uuid

import pytest

from apps.inventory import ledger
from apps.inventory.models import StockLevel, StockMovement
from apps.kernel.errors import ApiError
from apps.kernel.models import OutboxEvent

pytestmark = pytest.mark.django_db


def test_receipt_creates_level_movement_and_event(store):
    variant = uuid.uuid4()
    movement = ledger.apply_movement(store.pk, variant, 4, "receipt", reason="po 1")
    level = StockLevel.objects.get(store=store, variant_id=variant)
    assert (level.on_hand, level.reserved) == (4, 0)
    assert movement.qty == 4 and movement.type == "receipt"
    event = OutboxEvent.objects.get(type="inventory.stock.changed")
    assert event.version == 1
    assert event.payload == {
        "variant_id": str(variant),
        "store_id": str(store.pk),
        "on_hand": 4,
        "reserved": 0,
    }


def test_going_negative_raises_and_writes_nothing(store):
    variant = uuid.uuid4()
    ledger.apply_movement(store.pk, variant, 2, "receipt")
    with pytest.raises(ApiError) as exc:
        ledger.apply_movement(store.pk, variant, -3, "adjustment", reason="x")
    assert exc.value.code == "STOCK_UNAVAILABLE" and exc.value.status == 409
    assert exc.value.extra["shortages"][0]["available"] == 2
    assert StockMovement.objects.count() == 1
    assert StockLevel.objects.get(store=store, variant_id=variant).on_hand == 2


def test_negative_on_missing_level_creates_nothing(store):
    with pytest.raises(ApiError, match="STOCK_UNAVAILABLE"):
        ledger.apply_movement(store.pk, uuid.uuid4(), -1, "adjustment")
    assert not StockLevel.objects.exists()


def test_cannot_drop_below_reserved(store):
    variant = uuid.uuid4()
    ledger.apply_movement(store.pk, variant, 3, "receipt")
    level = StockLevel.objects.get(variant_id=variant)
    StockLevel.objects.filter(pk=level.pk).update(reserved=2)
    with pytest.raises(ApiError, match="STOCK_UNAVAILABLE"):
        ledger.apply_movement(store.pk, variant, -2, "adjustment")


@pytest.mark.parametrize("qty", [0, 1.5, True])
def test_invalid_qty(store, qty):
    with pytest.raises(ApiError, match="INVALID_QUANTITY"):
        ledger.apply_movement(store.pk, uuid.uuid4(), qty, "receipt")


def test_reserved_delta_moves_with_sale(store):
    variant = uuid.uuid4()
    ledger.apply_movement(store.pk, variant, 3, "receipt")
    StockLevel.objects.filter(variant_id=variant).update(reserved=2)
    ledger.apply_movement(store.pk, variant, -2, "sale", reserved_delta=-2)
    level = StockLevel.objects.get(variant_id=variant)
    assert (level.on_hand, level.reserved) == (1, 0)


def test_reconcile_reports_manual_corruption(store):
    variant = uuid.uuid4()
    ledger.apply_movement(store.pk, variant, 5, "receipt")
    assert ledger.reconcile_levels() == []
    StockLevel.objects.filter(variant_id=variant).update(on_hand=7)
    [mismatch] = ledger.reconcile_levels()
    assert (mismatch.field, mismatch.recorded, mismatch.expected) == ("on_hand", 7, 5)


def test_reconcile_task_audits_each_mismatch(store):
    from apps.audit.models import AuditLog
    from apps.inventory.tasks import reconcile_levels

    variant = uuid.uuid4()
    ledger.apply_movement(store.pk, variant, 5, "receipt")
    StockLevel.objects.filter(variant_id=variant).update(on_hand=1)
    assert reconcile_levels() == 1
    assert AuditLog.objects.filter(action="inventory.level.mismatch").count() == 1


def test_reconcile_task_is_scheduled_nightly():
    from django.conf import settings

    entries = {e["task"] for e in settings.CELERY_BEAT_SCHEDULE.values()}
    assert "inventory.reconcile_levels" in entries


def test_level_updated_at_advances(store):
    variant = uuid.uuid4()
    ledger.apply_movement(store.pk, variant, 1, "receipt")
    first = StockLevel.objects.get(variant_id=variant).updated_at
    ledger.apply_movement(store.pk, variant, 1, "receipt")
    assert StockLevel.objects.get(variant_id=variant).updated_at > first
