import pytest

from apps.inventory import receiving
from tests.catalog.conftest import client_for
from tests.inventory.conftest import make_store
from tests.shop import sellable_variants

pytestmark = pytest.mark.django_db
API = "/api/v1/reporting"


def test_role_gating():
    for role in ("customer", "support", "cashier", "warehouse"):
        assert client_for(role).get(f"{API}/dashboard").status_code == 403
    assert client_for(None).get(f"{API}/dashboard").status_code == 401
    for role in ("admin", "manager", "finance"):
        assert client_for(role).get(f"{API}/dashboard").status_code == 200


def test_every_report_runs_and_csv_matches():
    c = client_for("finance")
    for name in (
        "sales-by-day",
        "sales-by-product",
        "sales-by-category",
        "orders-by-status",
        "stock-value",
        "low-stock",
        "payments-summary",
        "wallet-liability",
        "cod-outstanding",
    ):
        r = c.get(f"{API}/reports/{name}")
        assert r.status_code == 200, name
        e = c.get(f"{API}/reports/{name}/export")
        assert e.status_code == 200 and e["Content-Type"].startswith("text/csv")
        assert e.content.decode().splitlines()[0].split(",") == r.json()["columns"]


def test_stock_value_and_low_stock_use_contracts():
    ids = sellable_variants(2, price="100.00", stock=3)
    c = client_for("manager")
    rows = c.get(f"{API}/reports/stock-value").json()["rows"]
    assert rows[-1] == {"product": "TOTAL", "on_hand": 6, "value": "600.00"}
    low = c.get(f"{API}/reports/low-stock?threshold=3").json()["rows"]
    assert len(low) == 2 and low[0]["available"] == 3
    assert c.get(f"{API}/reports/low-stock?threshold=2").json()["rows"] == []
    assert ids


def test_filters_validated_and_cached():
    c = client_for("admin")
    assert c.get(f"{API}/reports/nope").status_code == 404
    assert c.get(f"{API}/reports/sales-by-day?bogus=1").status_code == 400
    assert c.get(f"{API}/reports/sales-by-day?start=2026-02-01&end=2026-01-01").status_code == 400
    assert c.get(f"{API}/reports/sales-by-day?start=2020-01-01&end=2026-01-01").status_code == 400
    store = make_store("warehouse")
    v = sellable_variants(1, stock=1, store=store)
    first = c.get(f"{API}/reports/stock-value").json()
    receiving.receive_stock(store.pk, [(v[0], 5)])
    assert c.get(f"{API}/reports/stock-value").json() == first  # served from the short TTL cache
