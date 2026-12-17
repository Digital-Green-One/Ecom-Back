"""Real races on Postgres: a double checkout with one Idempotency-Key, and the last stock unit."""

import threading

import pytest
from django.db import connection

from apps.inventory import contracts as inventory
from apps.ordering.models import Order
from tests.catalog.conftest import client_for
from tests.ordering.conftest import checkout, fill_cart
from tests.shop import sellable_variants

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]


def race(fns):
    barrier, results = threading.Barrier(len(fns)), [None] * len(fns)

    def run(i, fn):
        try:
            barrier.wait()
            results[i] = fn()
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(fns)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    return results


def test_double_checkout_same_key_creates_one_order():
    variant = sellable_variants(1, "100.00", 5)[0]
    user = client_for("customer")
    fill_cart(user, variant, 1)
    responses = race([lambda: checkout(user, key="dup")] * 2)
    assert Order.objects.count() == 1
    assert {r.status_code for r in responses} <= {201, 409}
    assert 201 in {r.status_code for r in responses}
    assert inventory.get_availability([variant])[variant] == 4


def test_two_customers_race_for_the_last_unit():
    variant = sellable_variants(1, "100.00", 1)[0]
    a, b = client_for("customer"), client_for("customer")
    fill_cart(a, variant, 1)
    fill_cart(b, variant, 1)
    responses = race([lambda: checkout(a), lambda: checkout(b)])
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert Order.objects.count() == 1
