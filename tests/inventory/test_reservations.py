import uuid
from datetime import timedelta

import pytest
from django.db import transaction
from django.utils import timezone
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.inventory import ledger, reservations
from apps.inventory.models import Reservation, StockLevel
from apps.kernel.errors import ApiError
from tests.inventory.conftest import make_store
from tests.inventory.test_properties import assert_invariants

pytestmark = pytest.mark.django_db


def level(store, variant):
    return StockLevel.objects.get(store=store, variant_id=variant)


def stock(store, variant, qty):
    ledger.apply_movement(store.pk, variant, qty, "receipt")


def test_reserve_commit_flow(store):
    v = uuid.uuid4()
    stock(store, v, 5)
    order = uuid.uuid4()
    [r] = reservations.reserve(order, [(v, 2)], [store.pk])
    assert r.status == "active" and r.qty == 2
    assert (level(store, v).on_hand, level(store, v).reserved) == (5, 2)
    [movement] = reservations.commit_reservation(order)
    assert movement.type == "sale" and movement.qty == -2 and movement.reference_id == order
    assert (level(store, v).on_hand, level(store, v).reserved) == (3, 0)
    assert reservations.commit_reservation(order) == []  # second commit is a no-op
    with pytest.raises(ApiError) as exc:
        reservations.release_reservation(order)
    assert exc.value.code == "RESERVATION_NOT_ACTIVE" and exc.value.status == 409
    assert_invariants()


def test_release_frees_availability(store):
    v = uuid.uuid4()
    stock(store, v, 1)
    order = uuid.uuid4()
    reservations.reserve(order, [(v, 1)], [store.pk])
    assert reservations.release_reservation(order) == 1
    assert level(store, v).reserved == 0
    assert reservations.release_reservation(order) == 0
    with pytest.raises(ApiError, match="RESERVATION_NOT_ACTIVE"):
        reservations.commit_reservation(order)


def test_shortage_payload_and_all_or_nothing(store):
    a, b = uuid.uuid4(), uuid.uuid4()
    stock(store, a, 5)
    stock(store, b, 1)
    with pytest.raises(ApiError) as exc:
        reservations.reserve(uuid.uuid4(), [(a, 2), (b, 3)], [store.pk])
    assert exc.value.code == "STOCK_UNAVAILABLE" and exc.value.status == 409
    assert exc.value.extra["shortages"] == [{"variant_id": str(b), "requested": 3, "available": 1}]
    assert not Reservation.objects.exists()
    assert level(store, a).reserved == 0


def test_unknown_variant_is_a_shortage(store):
    v = uuid.uuid4()
    with pytest.raises(ApiError) as exc:
        reservations.reserve(uuid.uuid4(), [(v, 1)], [store.pk])
    assert exc.value.extra["shortages"][0]["available"] == 0
    assert not StockLevel.objects.exists()


def test_lines_split_across_stores_in_order(store, store2):
    a, b = uuid.uuid4(), uuid.uuid4()
    stock(store, a, 1)
    stock(store2, a, 5)
    stock(store2, b, 5)
    stock(store, b, 5)
    result = reservations.reserve(uuid.uuid4(), [(a, 2), (b, 1)], [store.pk, store2.pk])
    placed = {(r.variant_id, r.store_id) for r in result}
    assert placed == {(a, store2.pk), (b, store.pk)}


def test_duplicate_lines_are_merged(store):
    v = uuid.uuid4()
    stock(store, v, 3)
    [r] = reservations.reserve(uuid.uuid4(), [(v, 1), (v, 2)], [store.pk])
    assert r.qty == 3


def test_reserve_is_idempotent(store):
    v = uuid.uuid4()
    stock(store, v, 3)
    order = uuid.uuid4()
    first = reservations.reserve(order, [(v, 2)], [store.pk])
    again = reservations.reserve(order, [(v, 2)], [store.pk])
    assert [r.pk for r in again] == [r.pk for r in first]
    assert level(store, v).reserved == 2
    with pytest.raises(ApiError, match="RESERVATION_CONFLICT"):
        reservations.reserve(order, [(v, 1)], [store.pk])


def test_reserve_after_release_is_rejected(store):
    v = uuid.uuid4()
    stock(store, v, 3)
    order = uuid.uuid4()
    reservations.reserve(order, [(v, 1)], [store.pk])
    reservations.release_reservation(order)
    with pytest.raises(ApiError, match="RESERVATION_NOT_ACTIVE"):
        reservations.reserve(order, [(v, 1)], [store.pk])


@pytest.mark.parametrize("lines", [[], [("x", 1)], [(uuid.uuid4(), 0)]])
def test_invalid_lines(store, lines):
    with pytest.raises(ApiError):
        reservations.reserve(uuid.uuid4(), lines, [store.pk])


def test_commit_unknown_order_is_404():
    with pytest.raises(ApiError) as exc:
        reservations.commit_reservation(uuid.uuid4())
    assert exc.value.code == "RESERVATION_NOT_FOUND" and exc.value.status == 404


def test_expiry_releases_and_frees_availability(store):
    v = uuid.uuid4()
    stock(store, v, 1)
    order = uuid.uuid4()
    reservations.reserve(order, [(v, 1)], [store.pk], ttl=timedelta(minutes=1))
    assert reservations.expire_reservations() == 0
    assert reservations.expire_reservations(timezone.now() + timedelta(minutes=2)) == 1
    assert level(store, v).reserved == 0
    assert Reservation.objects.get().status == "expired"
    with pytest.raises(ApiError, match="RESERVATION_NOT_ACTIVE"):
        reservations.commit_reservation(order)
    reservations.reserve(uuid.uuid4(), [(v, 1)], [store.pk])  # available again


def test_commit_after_ttl_but_before_sweep_is_rejected(store):
    v = uuid.uuid4()
    stock(store, v, 1)
    order = uuid.uuid4()
    reservations.reserve(order, [(v, 1)], [store.pk], ttl=timedelta(seconds=-1))
    with pytest.raises(ApiError, match="RESERVATION_NOT_ACTIVE"):
        reservations.commit_reservation(order)
    assert level(store, v).on_hand == 1


def test_expire_task_and_beat_entry(store):
    from django.conf import settings as dj

    from apps.inventory.tasks import expire_reservations

    v = uuid.uuid4()
    stock(store, v, 1)
    reservations.reserve(uuid.uuid4(), [(v, 1)], [store.pk], ttl=timedelta(seconds=-1))
    assert expire_reservations() == 1
    [entry] = [
        e for e in dj.CELERY_BEAT_SCHEDULE.values() if e["task"] == "inventory.expire_reservations"
    ]
    assert entry["schedule"] == 60.0


def test_restock_return(store):
    v = uuid.uuid4()
    stock(store, v, 2)
    order = uuid.uuid4()
    reservations.reserve(order, [(v, 2)], [store.pk])
    reservations.commit_reservation(order)
    [m] = reservations.restock_return(order, [(v, 1)], store.pk)
    assert m.type == "return" and m.qty == 1
    assert level(store, v).on_hand == 1
    reservations.restock_return(order, [(v, 1)], store.pk)
    with pytest.raises(ApiError, match="RETURN_EXCEEDS_SALE"):
        reservations.restock_return(order, [(v, 1)], store.pk)
    assert_invariants()


def test_reconcile_detects_reserved_drift(store):
    v = uuid.uuid4()
    stock(store, v, 3)
    reservations.reserve(uuid.uuid4(), [(v, 2)], [store.pk])
    assert ledger.reconcile_levels() == []
    StockLevel.objects.filter(variant_id=v).update(reserved=1)
    [m] = ledger.reconcile_levels()
    assert (m.field, m.recorded, m.expected) == ("reserved", 1, 2)


VARIANTS = [uuid.UUID(int=i + 1) for i in range(2)]
actions = st.lists(
    st.tuples(
        st.sampled_from(["receive", "reserve", "commit", "release", "expire", "adjust"]),
        st.integers(0, 3),  # order index
        st.integers(0, 1),  # variant index
        st.integers(1, 4),
    ),
    max_size=30,
)


@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(actions)
def test_reservation_invariants(steps):
    with transaction.atomic():
        stores = [make_store(), make_store()]
        orders = [uuid.uuid4() for _ in range(4)]
        later = timezone.now() + timedelta(hours=1)
        for action, o, v, qty in steps:
            order, variant = orders[o], VARIANTS[v]
            try:
                with transaction.atomic():
                    if action == "receive":
                        ledger.apply_movement(stores[v].pk, variant, qty, "receipt")
                    elif action == "reserve":
                        reservations.reserve(order, [(variant, qty)], [s.pk for s in stores])
                    elif action == "commit":
                        reservations.commit_reservation(order)
                    elif action == "release":
                        reservations.release_reservation(order)
                    elif action == "expire":
                        reservations.expire_reservations(later)
                    else:
                        ledger.apply_movement(stores[0].pk, variant, -qty, "adjustment", reason="p")
            except ApiError as exc:
                assert exc.code in {
                    "STOCK_UNAVAILABLE",
                    "RESERVATION_NOT_ACTIVE",
                    "RESERVATION_NOT_FOUND",
                    "RESERVATION_CONFLICT",
                }
            assert_invariants()
        transaction.set_rollback(True)


def test_inactive_store_supplies_nothing(store):
    from apps.inventory.models import Store

    v = uuid.uuid4()
    stock(store, v, 2)
    Store.objects.filter(pk=store.pk).update(is_active=False)
    with pytest.raises(ApiError, match="STOCK_UNAVAILABLE"):
        reservations.reserve(uuid.uuid4(), [(v, 1)], [store.pk])
