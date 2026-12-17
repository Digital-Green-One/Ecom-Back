import uuid

import pytest

from apps.inventory import counts, receiving
from apps.inventory.models import StockLevel, StockMovement
from apps.kernel.errors import ApiError

pytestmark = pytest.mark.django_db


def test_finalize_adjusts_only_differing_lines(store, variants):
    a, b, c = variants
    receiving.receive_stock(store.pk, [(a, 5), (b, 3)])
    count = counts.start_count(store.pk)
    assert {line.variant_id: line.expected for line in count.lines.all()} == {a: 5, b: 3}
    counts.record_count(count.pk, a, 4)
    counts.record_count(count.pk, b, 3)
    movements = counts.finalize_count(count.pk)
    assert [(m.variant_id, m.qty, m.type) for m in movements] == [(a, -1, "adjustment")]
    assert movements[0].reason == f"stock count {count.pk}"
    assert StockLevel.objects.get(variant_id=a).on_hand == 4
    with pytest.raises(ApiError) as exc:
        counts.finalize_count(count.pk)
    assert exc.value.code == "COUNT_NOT_OPEN" and exc.value.status == 409
    with pytest.raises(ApiError, match="COUNT_NOT_OPEN"):
        counts.record_count(count.pk, a, 1)
    assert StockMovement.objects.filter(type="adjustment").count() == 1
    del c


def test_count_of_named_variants_includes_unstocked(store, variants):
    count = counts.start_count(store.pk, [variants[2]])
    counts.record_count(count.pk, variants[2], 2)
    [m] = counts.finalize_count(count.pk)
    assert m.qty == 2
    with pytest.raises(ApiError, match="VARIANT_NOT_FOUND"):
        counts.start_count(store.pk, [uuid.uuid4()])


def test_record_count_validation(store, variants):
    receiving.receive_stock(store.pk, [(variants[0], 1)])
    count = counts.start_count(store.pk)
    with pytest.raises(ApiError, match="INVALID_QUANTITY"):
        counts.record_count(count.pk, variants[0], -1)
    with pytest.raises(ApiError, match="COUNT_NOT_FOUND"):
        counts.record_count(count.pk, variants[1], 1)
    with pytest.raises(ApiError, match="COUNT_NOT_FOUND"):
        counts.record_count(uuid.uuid4(), variants[0], 1)
    counts.cancel_count(count.pk)
    with pytest.raises(ApiError, match="COUNT_NOT_OPEN"):
        counts.finalize_count(count.pk)
