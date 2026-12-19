import uuid
from datetime import date
from decimal import Decimal as D

import pytest
from django.db import connection

from apps.accounting import handlers, selectors, services, tax
from apps.accounting.models import JournalEntry, JournalLine, TaxCode
from apps.kernel.errors import ApiError
from tests.accounting.test_accounting import envelope
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/accounting"
START, END = date(2026, 12, 1), date(2026, 12, 31)


def delivered(total, vat, number="V1"):
    ev = envelope("order.delivered", {"grand_total": total, "vat_total": vat, "number": number})
    handlers.order_delivered(ev)
    return JournalEntry.objects.get(source_key=f"event:{ev.id}")


def test_seed_codes_and_triggers_survive_migration():
    assert TaxCode.objects.get(code="VAT15").rate == D("15.00")
    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM sqlite_master "
            "WHERE type='trigger' AND name LIKE 'accounting_journal%'"
        )
        assert cur.fetchone()[0] == 4


def test_vat_inclusive_rounding():
    assert tax.vat_inclusive(D("115.00"), D("15")) == D("15.00")
    assert tax.vat_inclusive(D("100.00"), D("15")) == D("13.04")


def test_sale_splits_net_revenue_and_output_vat():
    entry = delivered("1150.00", "150.00")
    by = {ln.account.code: ln for ln in entry.lines.select_related("tax_code", "account")}
    assert by["1100"].debit == D("1150.00")
    assert by["4000"].credit == D("1000.00") and by["4000"].tax_code.code == "VAT15"
    assert by["4000"].tax_amount == D("150.00")
    assert by["2200"].credit == D("150.00")
    assert selectors.account_balance("2200") == D("150.00")
    assert selectors.profit_and_loss(START, END)["revenue"] == D("1000.00")


def test_sale_without_vat_payload_is_unchanged():
    entry = delivered("500.00", "0.00", "V2")
    assert entry.lines.count() == 2 and selectors.account_balance("4000") == D("500.00")


def test_purchase_and_expense_input_vat_and_vat_return():
    delivered("1150.00", "150.00")
    client = client_for("finance")
    v = client.post(f"{API}/vendors", {"name": "V"}, format="json").json()
    p = client.post(
        f"{API}/purchases",
        {"vendor_id": v["id"], "purchased_on": "2026-12-02", "total": "230.00",
         "tax_code": "VAT15-IN"},
        format="json",
    )  # fmt: skip
    assert p.status_code == 201 and p.json()["vat_amount"] == "30.00", p.content
    e = client.post(
        f"{API}/expenses",
        {"spent_on": "2026-12-02", "account": "5200", "amount": "115.00", "tax_code": "VAT15-IN"},
        format="json",
    )
    assert e.status_code == 201 and e.json()["vat_amount"] == "15.00"
    assert selectors.account_balance("1300") == D("45.00")
    assert selectors.account_balance("1200") == D("200.00")
    r = client.get(f"{API}/reports/vat-return?start=2026-12-01&end=2026-12-31").json()
    assert (r["output_vat"], r["input_vat"], r["net_payable"]) == ("150.00", "45.00", "105.00")
    by = {x["code"]: x for x in r["rows"]}
    assert by["VAT15"]["taxable"] == "1000.00" and by["VAT15-IN"]["taxable"] == "300.00"
    csv = client.get(f"{API}/reports/vat-return.csv?start=2026-12-01&end=2026-12-31")
    assert csv.status_code == 200 and csv["Content-Type"].startswith("text/csv")
    assert ",Net VAT payable,,,,105.00" in csv.content.decode().replace("\r", "")
    bad = client.post(
        f"{API}/expenses",
        {"spent_on": "2026-12-02", "account": "5200", "amount": "10.00", "tax_code": "VAT15"},
        format="json",
    )
    assert bad.json()["code"] == "TAX_KIND_MISMATCH"


def test_reversal_nets_vat_return():
    entry = delivered("1150.00", "150.00")
    services.reverse_entry(None_actor(), entry.pk, "x", date(2026, 12, 3))
    r = tax.vat_return(START, END)
    assert r["output_vat"] == D("0.00")
    assert JournalLine.objects.filter(entry__reverses=entry, tax_code__isnull=False).count() == 1


def None_actor():
    from apps.kernel.actor import Actor

    return Actor(uuid.uuid4(), frozenset({"admin"}), frozenset())


def test_tax_code_api_validation_and_versioning():
    c = client_for("finance")
    url = f"{API}/tax-codes"

    def make(code, rate="5.00"):
        body = {"code": code, "name": "Reduced", "rate": rate, "kind": "output"}
        return c.post(url, body, format="json")

    r = make("VAT5")
    assert r.status_code == 201, r.content
    assert make("VAT5").json()["code"] == "TAX_CODE_EXISTS"
    assert make("BAD", "120").status_code == 400
    tid = r.json()["id"]
    stale = c.patch(f"{url}/{tid}", {"rate": "7.50"}, format="json", HTTP_IF_MATCH='"9"')
    assert stale.status_code == 412
    ok = c.patch(
        f"{url}/{tid}", {"rate": "7.50", "active": False}, format="json", HTTP_IF_MATCH='"1"'
    )
    assert ok.json()["rate"] == "7.50" and ok.json()["active"] is False
    assert len(c.get(url).json()) == 3
    with pytest.raises(ApiError):
        tax.get_by_code("VAT5", "output", END)  # inactive
    assert client_for("manager").get(url).status_code == 403
