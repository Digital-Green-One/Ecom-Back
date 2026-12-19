import uuid
from datetime import date
from decimal import Decimal

import pytest

from apps.accounting import ledger_reports as lr
from apps.accounting import services
from apps.accounting.models import Account
from apps.kernel.actor import Actor
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
D = Decimal
API = "/api/v1/accounting/reports"


def post(lines, day, memo="t"):
    return services.post_entry(lines, memo, f"k{uuid.uuid4()}", day)


def ledger(client, **params):
    return client.get(f"{API}/general-ledger", params)


def test_running_balance_and_opening():
    post([("1010", D(100), 0), ("4000", 0, D(100))], date(2026, 1, 5))
    post([("1010", D(50), 0), ("4000", 0, D(50))], date(2026, 2, 5))
    post([("1010", 0, D(30)), ("5100", D(30), 0)], date(2026, 2, 6))
    admin = client_for("admin")
    body = ledger(admin, account="1010", **{"from": "2026-02-01"}).json()
    assert body["opening_balance"] == "100.00"
    assert [r["balance"] for r in body["results"]] == ["150.00", "120.00"]
    assert body["closing_balance"] == "120.00"
    # credit-normal account runs on the credit side
    rev = ledger(admin, account="4000").json()
    assert [r["balance"] for r in rev["results"]] == ["100.00", "150.00"]
    assert rev["account"]["normal_side"] == "credit"


def test_pagination_keeps_running_balance():
    for i in range(5):
        post([("1010", D(10), 0), ("4000", 0, D(10))], date(2026, 3, 1 + i))
    admin = client_for("admin")
    p1 = ledger(admin, account="1010", page_size=2).json()
    assert [r["balance"] for r in p1["results"]] == ["10.00", "20.00"] and p1["next"]
    p2 = ledger(admin, account="1010", page_size=2, cursor=p1["next"]).json()
    assert [r["balance"] for r in p2["results"]] == ["30.00", "40.00"]
    p3 = ledger(admin, account="1010", page_size=2, cursor=p2["next"]).json()
    assert [r["balance"] for r in p3["results"]] == ["50.00"] and p3["next"] is None
    assert p3["closing_balance"] == "50.00"
    assert ledger(admin, account="1010", cursor="!!").status_code == 400


def test_reversal_nets_to_zero():
    e = post([("1010", D(40), 0), ("4000", 0, D(40))], date(2026, 4, 1))
    services.reverse_entry(
        Actor(uuid.uuid4(), frozenset({"admin"}), frozenset()), e.pk, "oops", date(2026, 4, 2)
    )
    body = ledger(client_for("admin"), account="1010").json()
    assert [r["balance"] for r in body["results"]] == ["40.00", "0.00"]
    assert body["closing_balance"] == "0.00"


def test_header_aggregates_descendants():
    assets = Account.objects.get(code="1010").parent
    if assets is None:
        header = Account.objects.create(
            code="1000", name="Current", type="asset", is_postable=False
        )
        for code in ("1010", "1020"):
            Account.objects.filter(code=code).update(parent=header)
    else:
        header = assets
    post([("1010", D(70), 0), ("4000", 0, D(70))], date(2026, 5, 1))
    post([("1020", D(30), 0), ("4000", 0, D(30))], date(2026, 5, 2))
    body = ledger(client_for("admin"), account=str(header.pk)).json()
    codes = {r["account_code"] for r in body["results"]}
    assert {"1010", "1020"} <= codes
    assert body["closing_balance"] == str(lr.general_ledger(header, None, None)["closing_balance"])
    assert D(body["closing_balance"]) >= D("100.00")


def test_unknown_account_and_csv():
    admin = client_for("admin")
    assert ledger(admin, account="nope").json()["code"] == "ACCOUNT_NOT_FOUND"
    post([("1010", D(5), 0), ("4000", 0, D(5))], date(2026, 6, 1), memo="=cmd")
    r = ledger(admin, account="1010", format="csv")
    assert r["Content-Type"].startswith("text/csv")
    text = r.content.decode()
    assert "Opening balance" in text and "'=cmd" in text
    assert admin.get(f"{API}/balance-sheet", {"format": "csv"}).status_code == 200


def test_balance_sheet_balances_with_earnings():
    post([("1010", D(1000), 0), ("3000", 0, D(1000))], date(2026, 1, 1))
    post([("1010", D(300), 0), ("4000", 0, D(300))], date(2026, 1, 2))
    post([("5100", D(120), 0), ("1010", 0, D(120))], date(2026, 1, 3))
    admin = client_for("admin")
    body = admin.get(f"{API}/balance-sheet", {"as_of": "2026-01-31"}).json()
    sec = {s["key"]: s for s in body["sections"]}
    assert sec["asset"]["total"] == "1180.00"
    assert sec["equity"]["total"] == "1000.00"
    assert body["current_earnings"] == "180.00"
    assert body["balanced"] is True
    assert body["total_assets"] == body["total_liabilities_and_equity"] == "1180.00"
    early = admin.get(f"{API}/balance-sheet", {"as_of": "2025-12-31"}).json()
    assert early["balanced"] is True and early["total_assets"] == "0.00"


@pytest.mark.parametrize("role", ["customer", "manager", "support", None])
def test_role_gating(role):
    c = client_for(role)
    assert c.get(f"{API}/general-ledger", {"account": "1010"}).status_code in (401, 403)
    assert c.get(f"{API}/balance-sheet").status_code in (401, 403)
    assert client_for("finance").get(f"{API}/balance-sheet").status_code == 200
