"""Light cost tracking: running average, freeze at delivery, performance endpoint, profit report."""

import itertools
from decimal import Decimal

import pytest

from apps.catalog import pricing
from apps.catalog.models import Product
from apps.inventory import receiving
from apps.inventory.models import StockMovement, VariantCost
from apps.kernel.money import Money
from tests.catalog.conftest import client_for
from tests.ordering.conftest import place, staff
from tests.ordering.test_lifecycle import advance
from tests.shop import sellable_variants

pytestmark = pytest.mark.django_db
API = "/api/v1"
_keys = itertools.count(1)


def receive(client, store, variant, qty, cost=None):
    line = {"variant": str(variant), "qty": qty, **({} if cost is None else {"unit_cost": cost})}
    return client.post(
        f"{API}/stock/receipts",
        {"store": str(store.pk), "lines": [line]},
        format="json",
        HTTP_IDEMPOTENCY_KEY=f"cost-{next(_keys)}",
    )


def avg(variant):
    row = VariantCost.objects.filter(variant_id=variant).first()
    return row and row.avg_cost


def deliver(variant, qty=1):
    manager = staff("manager")
    order = place(client_for("customer"), variant, qty)
    return advance(manager, order, "confirmed", "packed", "shipped", "delivered")


def test_average_math(store):
    (v,) = sellable_variants(1, stock=0, store=store)
    receiving.receive_stock(store.pk, [(v, 10)], unit_costs={v: Decimal("10")})
    assert avg(v) == Decimal("10.00")
    receiving.receive_stock(store.pk, [(v, 10)], unit_costs={v: Decimal("20")})
    assert avg(v) == Decimal("15.00")  # (10*10 + 10*20) / 20
    last = StockMovement.objects.filter(variant_id=v).order_by("-created_at").first()
    assert (last.unit_cost, last.avg_cost_after) == (Decimal("20.00"), Decimal("15.00"))
    receiving.receive_stock(store.pk, [(v, 5)])  # no cost: average untouched, no cost on movement
    assert avg(v) == Decimal("15.00")


def test_stock_without_cost_carries_no_weight(store):
    (v,) = sellable_variants(1, stock=10, store=store)  # 10 units, cost unknown
    receiving.receive_stock(store.pk, [(v, 5)], unit_costs={v: Decimal("8")})
    assert avg(v) == Decimal("8.00")


def test_cost_roles_and_visibility(store):
    (v,) = sellable_variants(1, stock=0, store=store)
    r = receive(client_for("manager"), store, v, 4, "12.50")
    assert r.status_code == 201
    assert r.json()["movements"][0]["unit_cost"] == "12.50"
    assert r.json()["movements"][0]["avg_cost_after"] == "12.50"
    # a warehouse keeper's cost is ignored and hidden
    keeper = client_for("warehouse", [store.pk])
    r = receive(keeper, store, v, 4, "99.00")
    assert r.status_code == 201 and "unit_cost" not in r.json()["movements"][0]
    assert avg(v) == Decimal("12.50")
    listing = {"manager": True, "finance": True, "admin": True}
    for role, sees in {**listing, "support": False}.items():
        rows = client_for(role).get(f"{API}/stock/movements?variant={v}").json()["results"]
        assert all(("unit_cost" in m) is sees for m in rows), role
    assert receive(client_for("manager"), store, v, 1, "-1").status_code == 400


def test_cost_frozen_at_delivery_and_unaffected_by_later_stock_in(store):
    (v,) = sellable_variants(1, stock=0, store=store)
    receiving.receive_stock(store.pk, [(v, 20)], unit_costs={v: Decimal("40")})
    order = deliver(v, 2)
    from apps.ordering.models import OrderLine

    line = OrderLine.objects.get(order_id=order["id"])
    assert line.unit_cost == Decimal("40.00")
    receiving.receive_stock(store.pk, [(v, 20)], unit_costs={v: Decimal("80")})
    assert avg(v) == Decimal("61.05")  # (18*40 + 20*80) / 38
    line.refresh_from_db()
    assert line.unit_cost == Decimal("40.00")
    from apps.kernel.outbox import OutboxEvent

    event = OutboxEvent.objects.get(type="order.delivered")
    assert event.payload["lines"][0]["unit_cost"] == "40.00"


def test_performance_endpoint_roles_and_cost_unknown(store):
    v1, v2 = sellable_variants(2, price="100.00", stock=0, store=store)
    product = Product.objects.get(variants__pk=v1)
    url = f"{API}/products/{product.pk}/performance"
    for role in ("customer", "warehouse", "support"):
        assert client_for(role).get(url).status_code == 403, role
    receiving.receive_stock(store.pk, [(v1, 10)], unit_costs={v1: Decimal("30")})
    receiving.receive_stock(store.pk, [(v2, 10)])  # v2 cost unknown
    deliver(v1, 2)
    deliver(v2, 3)
    pricing.set_price(v1, Money.of("120.00"))
    data = client_for("finance").get(url).json()
    rows = {r["variant_id"]: r for r in data["variants"]}
    a, b = rows[str(v1)], rows[str(v2)]
    assert (a["sold_qty"], a["revenue"], a["avg_selling_price"]) == (2, "200.00", "100.00")
    assert (a["avg_cost"], a["profit"], a["cost_unknown_qty"], a["stock_left"]) == (
        "30.00", "140.00", 0, 8,
    )  # fmt: skip
    assert a["sales_by_price"] == [{"unit_price": "100.00", "qty": 2}]
    assert [p["amount"] for p in a["price_history"]] == ["100.00", "120.00"]
    assert (b["profit"], b["avg_cost"], b["cost_unknown_qty"], b["sold_qty"]) == (None, None, 3, 3)
    assert data["totals"]["sold_qty"] == 5 and data["totals"]["cost_unknown_qty"] == 3
    assert data["totals"]["profit"] == "140.00"
    assert [(h["unit_cost"], h["avg_cost_after"]) for h in data["cost_history"]] == [
        ("30.00", "30.00")
    ]
    assert client_for("manager").get(url + "?start=2999-01-01").json()["totals"]["sold_qty"] == 0
    assert client_for("manager").get(f"{API}/products/{store.pk}/performance").status_code == 404


def test_performance_query_count_is_constant(store, django_assert_max_num_queries):
    def run(n):
        ids = sellable_variants(n, stock=5, store=store)
        product = Product.objects.get(variants__pk=ids[0])
        client = client_for("manager")
        url = f"{API}/products/{product.pk}/performance"
        client.get(url)  # warm up (auth/session lookups)
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            assert len(client.get(url).json()["variants"]) == n
        return len(ctx)

    small, large = run(2), run(20)
    assert large == small, (small, large)
    with django_assert_max_num_queries(30):
        client_for("manager").get(f"{API}/products/{Product.objects.first().pk}/performance")


def test_profit_by_product_report_and_export(store):
    (v,) = sellable_variants(1, price="100.00", stock=0, store=store)
    receiving.receive_stock(store.pk, [(v, 10)], unit_costs={v: Decimal("60")})
    deliver(v, 2)
    finance = client_for("finance")
    r = finance.get(f"{API}/reporting/reports/profit-by-product").json()
    row = r["rows"][0]
    assert (row["qty"], row["revenue"], row["cost"], row["profit"], row["margin_pct"]) == (
        2, "200.00", "120.00", "80.00", "40.00",
    )  # fmt: skip
    assert finance.get(f"{API}/reporting/reports/profit-by-product/export").status_code == 200
    assert (
        client_for("support").get(f"{API}/reporting/reports/profit-by-product").status_code == 403
    )
