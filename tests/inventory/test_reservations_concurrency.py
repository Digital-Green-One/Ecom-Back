"""Real concurrency on Postgres: row locks must prevent oversell and double counting."""

import threading
import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone

from apps.inventory import ledger, reservations
from apps.inventory.models import Reservation, StockLevel, StockMovement
from apps.kernel.errors import ApiError
from tests.inventory.conftest import make_store

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]


def run_threads(fns):
    barrier = threading.Barrier(len(fns))
    results = [None] * len(fns)

    def wrap(i, fn):
        try:
            barrier.wait()
            results[i] = ("ok", fn())
        except ApiError as exc:
            results[i] = ("error", exc.code)
        except Exception as exc:  # noqa: BLE001 - surfaced by the assertion below
            results[i] = ("crash", repr(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=wrap, args=(i, fn)) for i, fn in enumerate(fns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return results


def test_eight_threads_reserving_last_unit_yield_one_success():
    store = make_store()
    variant = uuid.uuid4()
    ledger.apply_movement(store.pk, variant, 1, "receipt")
    fns = [
        (lambda: reservations.reserve(uuid.uuid4(), [(variant, 1)], [store.pk])) for _ in range(8)
    ]
    results = run_threads(fns)
    assert [r[0] for r in results].count("ok") == 1, results
    assert all(r == ("error", "STOCK_UNAVAILABLE") for r in results if r[0] != "ok"), results
    level = StockLevel.objects.get(variant_id=variant)
    assert (level.on_hand, level.reserved) == (1, 1)
    assert Reservation.objects.count() == 1


@pytest.mark.parametrize("attempt", range(5))
def test_expiry_racing_commit_never_double_counts(attempt):
    store = make_store()
    variant = uuid.uuid4()
    ledger.apply_movement(store.pk, variant, 3, "receipt")
    order = uuid.uuid4()
    reservations.reserve(order, [(variant, 2)], [store.pk], ttl=timedelta(minutes=5))
    later = timezone.now() + timedelta(minutes=6)

    def commit():
        # commit sees the reservation as still valid at its own clock (inside TTL)
        return reservations.commit_reservation(order)

    results = run_threads([commit, lambda: reservations.expire_reservations(later)])
    assert all(r[0] != "crash" for r in results), results
    level = StockLevel.objects.get(variant_id=variant)
    status = Reservation.objects.get().status
    sales = StockMovement.objects.filter(type="sale").count()
    assert level.reserved == 0
    if status == "committed":
        assert (level.on_hand, sales) == (1, 1)
    else:
        assert status == "expired" and (level.on_hand, sales) == (3, 0)
    assert ledger.reconcile_levels() == []
