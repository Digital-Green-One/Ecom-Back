import io
import json
import uuid
import zipfile
from datetime import timedelta
from xml.etree import ElementTree

import pytest
from django.utils import timezone

from apps.fulfillment.models import Shipment
from apps.reporting import selectors, xlsx
from tests.catalog.conftest import client_for
from tests.ordering.conftest import _clean_context, place, staff, store, variants  # noqa: F401
from tests.ordering.test_lifecycle import advance, move

pytestmark = pytest.mark.django_db
API = "/api/v1/reporting"
NEW = ("sales-by-store", "returns-summary", "top-customers", "purchases-by-supplier", "cod-aging")


def test_every_report_runs_and_exports_both_formats():
    finance = client_for("finance")
    for name in selectors.REPORTS:
        assert finance.get(f"{API}/reports/{name}").status_code == 200, name
        assert finance.get(f"{API}/reports/{name}/export?format=xlsx").status_code == 200, name
    assert set(NEW) <= set(selectors.REPORTS)
    assert "gross-margin-by-product" not in selectors.REPORTS  # no cost data exists


def test_restricted_reports_are_finance_and_admin_only():
    manager = client_for("manager")
    for name in ("top-customers", "purchases-by-supplier"):
        for suffix in ("", "/export"):
            r = manager.get(f"{API}/reports/{name}{suffix}")
            assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN", (name, suffix)
        assert client_for("admin").get(f"{API}/reports/{name}").status_code == 200
    # unknown names stay 404 for everyone
    assert manager.get(f"{API}/reports/nope").status_code == 404
    listed = {r["name"] for r in manager.get(f"{API}/reports").json()}
    assert "sales-by-day" in listed and "top-customers" not in listed
    assert "top-customers" in {
        r["name"] for r in client_for("finance").get(f"{API}/reports").json()
    }
    assert client_for("support").get(f"{API}/reports").status_code == 403


def test_store_customer_and_return_reports(variants, store):
    buyer = client_for("customer")
    admin = staff("admin")
    advance(admin, place(buyer, variants[0], 2), "confirmed")
    cancelled = place(client_for("customer"), variants[1], 1)
    assert move(admin, cancelled, "cancelled", reason="test").status_code == 200
    finance = client_for("finance")

    by_store = finance.get(f"{API}/reports/sales-by-store").json()["rows"]
    assert by_store == [{"store": store.name, "orders": 1, "qty": 2, "revenue": "200.00"}]

    top = finance.get(f"{API}/reports/top-customers").json()
    assert top["columns"] == ["customer_ref", "orders", "revenue", "avg_order"]
    assert [(r["orders"], r["revenue"]) for r in top["rows"]] == [(1, "300.00")]
    assert "01712345678" not in json.dumps(top) and "Rahim" not in json.dumps(top)

    returns = {r["status"]: r for r in finance.get(f"{API}/reports/returns-summary").json()["rows"]}
    assert returns["cancelled"]["orders"] == 1 and returns["cancelled"]["share_percent"] == "50.00"


def test_purchases_by_supplier_and_cod_aging():
    finance = client_for("finance")
    vendor = finance.post("/api/v1/accounting/vendors", {"name": "Acme"}, format="json").json()
    today = timezone.now().date().isoformat()
    for total, paid in (("500.00", False), ("200.00", True)):
        r = finance.post(
            "/api/v1/accounting/purchases",
            {"vendor_id": vendor["id"], "purchased_on": today, "total": total, "paid": paid},
            format="json",
        )
        assert r.status_code == 201, r.content
    rows = finance.get(f"{API}/reports/purchases-by-supplier").json()["rows"]
    assert rows == [
        {"vendor": "Acme", "purchases": 2, "total": "700.00", "paid": "200.00", "unpaid": "500.00"}
    ]

    def shipment(age_days, cod, collected=0, remitted=0):
        s = Shipment.objects.create(
            order_id=uuid.uuid4(),
            order_number="N",
            courier="manual",
            recipient_name="x",
            recipient_phone="01700000000",
            recipient_address="a",
            cod_amount=cod,
            cod_collected=collected,
            cod_remitted=remitted,
        )
        Shipment.objects.filter(pk=s.pk).update(
            created_at=timezone.now() - timedelta(days=age_days)
        )

    shipment(2, 100)
    shipment(20, 300, collected=300, remitted=100)
    shipment(40, 50, collected=50, remitted=50)  # settled: not aging
    rows = {r["bucket"]: r for r in finance.get(f"{API}/reports/cod-aging").json()["rows"]}
    assert (
        rows["0-7 days"]["awaiting_collection"] == "100.00" and rows["0-7 days"]["shipments"] == 1
    )
    assert rows["15-30 days"]["awaiting_remittance"] == "200.00"
    assert rows["31+ days"]["shipments"] == 0


def test_xlsx_export_is_a_valid_workbook():
    c = client_for("finance")
    r = c.get(f"{API}/reports/wallet-liability/export?format=xlsx")
    assert r.status_code == 200
    assert r["Content-Type"].startswith("application/vnd.openxmlformats-officedocument")
    assert r["Content-Disposition"].endswith('.xlsx"') and r["Cache-Control"] == "private, no-store"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    for name in z.namelist():
        ElementTree.fromstring(z.read(name))  # every part is well-formed XML
    assert b"wallets" in z.read("xl/worksheets/sheet1.xml")
    assert c.get(f"{API}/reports/wallet-liability/export?format=pdf").status_code == 400
    csv = c.get(f"{API}/reports/wallet-liability/export")
    assert csv["Content-Type"].startswith("text/csv")


def test_xlsx_cells_never_become_formulas():
    data = xlsx.to_xlsx(
        {
            "name": "x",
            "columns": ["a", "b", "c"],
            "rows": [{"a": "=1+1", "b": "12.50", "c": "<&\x01>"}],
        }
    )
    sheet = zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml").decode()
    root = ElementTree.fromstring(sheet)
    assert "<f>" not in sheet
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    cells = {c.get("r"): c for c in root.iterfind(".//m:c", ns)}
    assert cells["A2"].get("t") == "inlineStr" and cells["A2"].find(".//m:t", ns).text == "=1+1"
    assert cells["B2"].get("t") is None and cells["B2"].find("m:v", ns).text == "12.50"
    assert cells["C2"].find(".//m:t", ns).text == "<&>"
