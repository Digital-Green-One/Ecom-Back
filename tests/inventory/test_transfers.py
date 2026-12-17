import uuid

import pytest
from django.db import transaction
from django.db.models import Sum
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.inventory import receiving, transfers
from apps.inventory.models import StockLevel, StockMovement, StockTransfer
from apps.kernel.errors import ApiError
from tests.inventory.conftest import make_store, make_variants
from tests.inventory.test_properties import assert_invariants

pytestmark = pytest.mark.django_db


def on_hand(store, variant):
    level = StockLevel.objects.filter(store=store, variant_id=variant).first()
    return level.on_hand if level else 0


def test_flow_with_partial_receive_and_close(store, store2, variants):
    a, b, _ = variants
    receiving.receive_stock(store.pk, [(a, 5), (b, 5)])
    t = transfers.create_transfer(store.pk, store2.pk, [(a, 3), (b, 2)])
    assert t.status == "draft" and t.reference.startswith("TR-")
    transfers.dispatch(t.pk)
    t.refresh_from_db()
    assert t.status == "in_transit"
    assert (on_hand(store, a), on_hand(store2, a)) == (2, 0)
    assert sum(line.in_transit for line in t.lines.all()) == 5
    transfers.receive(t.pk, {a: 3, b: 1})
    t.refresh_from_db()
    assert t.status == "in_transit" and on_hand(store2, a) == 3
    with pytest.raises(ApiError, match="TRANSFER_OVER_RECEIPT"):
        transfers.receive(t.pk, {b: 2})
    with pytest.raises(ApiError) as exc:
        transfers.cancel(t.pk)
    assert exc.value.code == "TRANSFER_NOT_CANCELLABLE"
    transfers.close(t.pk, "lost in transit")
    t.refresh_from_db()
    assert t.status == "closed" and on_hand(store2, b) == 1
    write_off = StockMovement.objects.get(type="adjustment")
    assert (write_off.qty, write_off.store_id, write_off.reason) == (
        -1,
        store2.pk,
        "lost in transit",
    )
    assert_invariants()


def test_full_receive_completes(store, store2, variants):
    receiving.receive_stock(store.pk, [(variants[0], 2)])
    t = transfers.create_transfer(store.pk, store2.pk, [(variants[0], 2)])
    transfers.dispatch(t.pk)
    transfers.receive(t.pk, {variants[0]: 2})
    t.refresh_from_db()
    assert t.status == "received"
    with pytest.raises(ApiError) as exc:
        transfers.cancel(t.pk)
    assert exc.value.code == "TRANSFER_NOT_CANCELLABLE" and exc.value.status == 409
    assert (on_hand(store, variants[0]), on_hand(store2, variants[0])) == (0, 2)


def test_cancel_in_transit_returns_stock_exactly_once(store, store2, variants):
    receiving.receive_stock(store.pk, [(variants[0], 4)])
    t = transfers.create_transfer(store.pk, store2.pk, [(variants[0], 3)])
    transfers.dispatch(t.pk)
    transfers.cancel(t.pk)
    assert on_hand(store, variants[0]) == 4
    with pytest.raises(ApiError, match="TRANSFER_NOT_CANCELLABLE"):
        transfers.cancel(t.pk)
    assert on_hand(store, variants[0]) == 4 and on_hand(store2, variants[0]) == 0


def test_cancel_draft_moves_nothing(store, store2, variants):
    t = transfers.create_transfer(store.pk, store2.pk, [(variants[0], 3)])
    assert transfers.cancel(t.pk).status == "cancelled"
    assert not StockMovement.objects.exists()


def test_dispatch_more_than_available(store, store2, variants):
    receiving.receive_stock(store.pk, [(variants[0], 1)])
    t = transfers.create_transfer(store.pk, store2.pk, [(variants[0], 2), (variants[1], 1)])
    with pytest.raises(ApiError) as exc:
        transfers.dispatch(t.pk)
    assert exc.value.code == "STOCK_UNAVAILABLE"
    assert len(exc.value.extra["shortages"]) == 2
    t.refresh_from_db()
    assert t.status == "draft" and on_hand(store, variants[0]) == 1


def test_validation(store, store2, variants):
    with pytest.raises(ApiError, match="TRANSFER_SAME_STORE"):
        transfers.create_transfer(store.pk, store.pk, [(variants[0], 1)])
    with pytest.raises(ApiError, match="VARIANT_NOT_FOUND"):
        transfers.create_transfer(store.pk, store2.pk, [(uuid.uuid4(), 1)])
    with pytest.raises(ApiError, match="TRANSFER_NOT_FOUND"):
        transfers.dispatch(uuid.uuid4())
    t = transfers.create_transfer(store.pk, store2.pk, [(variants[0], 1)])
    with pytest.raises(ApiError, match="TRANSFER_INVALID_STATE"):
        transfers.receive(t.pk, {variants[0]: 1})
    with pytest.raises(ApiError, match="REASON_REQUIRED"):
        transfers.close(t.pk, "")


def total_units() -> int:
    levels = StockLevel.objects.aggregate(s=Sum("on_hand"))["s"] or 0
    in_transit = sum(
        line.qty_shipped - line.qty_received
        for t in StockTransfer.objects.filter(status="in_transit")
        for line in t.lines.all()
    )
    written_off = -(
        StockMovement.objects.filter(type="adjustment", reference_type="transfer").aggregate(
            s=Sum("qty")
        )["s"]
        or 0
    )
    return levels + in_transit + written_off


steps_strategy = st.lists(
    st.tuples(
        st.sampled_from(["create", "dispatch", "receive", "cancel", "close"]),
        st.integers(0, 2),  # store / transfer index
        st.integers(1, 6),
    ),
    max_size=20,
)


@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(steps_strategy)
def test_units_are_conserved_across_transfers(steps):
    with transaction.atomic():
        stores = [make_store(), make_store(), make_store()]
        [variant] = make_variants(1)
        for s in stores:
            receiving.receive_stock(s.pk, [(variant, 5)])
        start = total_units()
        made = []
        for action, i, qty in steps:
            try:
                with transaction.atomic():
                    if action == "create":
                        made.append(
                            transfers.create_transfer(
                                stores[i].pk, stores[(i + 1) % 3].pk, [(variant, qty)]
                            ).pk
                        )
                    elif made:
                        t = made[i % len(made)]
                        if action == "dispatch":
                            transfers.dispatch(t)
                        elif action == "receive":
                            transfers.receive(t, {variant: qty})
                        elif action == "cancel":
                            transfers.cancel(t)
                        else:
                            transfers.close(t, "write-off")
            except ApiError:
                pass
            assert total_units() == start
            assert_invariants()
        transaction.set_rollback(True)
