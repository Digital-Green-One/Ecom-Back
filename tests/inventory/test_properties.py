"""Property tests: the ledger invariants hold for any sequence of operations."""

import uuid

import pytest
from django.db import transaction
from django.db.models import Sum
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.inventory import ledger
from apps.inventory.models import StockLevel, StockMovement
from apps.kernel.errors import ApiError
from tests.inventory.conftest import make_store

pytestmark = pytest.mark.django_db

VARIANTS = [uuid.UUID(int=i + 1) for i in range(3)]

ops = st.lists(
    st.tuples(
        st.sampled_from(["receipt", "adjustment", "transfer"]),
        st.integers(0, 1),  # store index
        st.integers(0, 2),  # variant index
        st.integers(-5, 8).filter(bool),
    ),
    max_size=25,
)


def assert_invariants():
    for level in StockLevel.objects.all():
        total = (
            StockMovement.objects.filter(
                store_id=level.store_id, variant_id=level.variant_id
            ).aggregate(s=Sum("qty"))["s"]
            or 0
        )
        assert level.on_hand == total
        assert 0 <= level.reserved <= level.on_hand
    assert ledger.reconcile_levels() == []


@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(ops)
def test_ledger_invariants(steps):
    with transaction.atomic():
        stores = [make_store(), make_store()]
        for kind, s, v, qty in steps:
            store, variant = stores[s], VARIANTS[v]
            try:
                if kind == "receipt":
                    ledger.apply_movement(store.pk, variant, abs(qty), "receipt")
                elif kind == "adjustment":
                    ledger.apply_movement(store.pk, variant, qty, "adjustment", reason="p")
                else:
                    with transaction.atomic():
                        other = stores[1 - s]
                        ledger.apply_movement(store.pk, variant, -abs(qty), "transfer_out")
                        ledger.apply_movement(other.pk, variant, abs(qty), "transfer_in")
            except ApiError as exc:
                assert exc.code == "STOCK_UNAVAILABLE"
            assert_invariants()
        transaction.set_rollback(True)
