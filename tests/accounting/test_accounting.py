import importlib
import uuid
from datetime import date
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction

from apps.accounting import contracts, handlers, selectors, services
from apps.accounting.models import JournalEntry, JournalLine
from apps.kernel.errors import ApiError
from apps.kernel.events import EventEnvelope
from apps.kernel.outbox import publish_event, relay_pending
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
D = Decimal
TODAY = date(2026, 12, 1)
API = "/api/v1/accounting"


def post(lines, key=None, day=TODAY):
    return services.post_entry(lines, "t", key or f"k{uuid.uuid4()}", day)


def envelope(type_, payload):
    return EventEnvelope(
        uuid.uuid4(),
        type_,
        1,
        "x",
        uuid.uuid4(),
        __import__("django.utils.timezone").utils.timezone.now(),
        payload,
    )


def test_entry_must_balance_and_be_positive():
    for lines in (
        [("1010", D(5), 0), ("4000", 0, D(4))],
        [("1010", D(5), D(5)), ("4000", 0, D(5))],
    ):
        with pytest.raises(ApiError):
            post(lines)
    with pytest.raises(ApiError) as e:
        post([("1010", D(5), 0), ("9999", 0, D(5))])
    assert e.value.code == "ACCOUNT_NOT_FOUND"


def test_db_rejects_unbalanced_header_and_mutation():
    entry = post([("1010", D(5), 0), ("4000", 0, D(5))])
    with pytest.raises(IntegrityError), transaction.atomic():
        JournalEntry.objects.create(
            entry_date=TODAY, source_key="bad", debit_total=D(5), credit_total=D(4)
        )
    for model, field in ((JournalEntry, "memo"), (JournalLine, "debit")):
        row = model.objects.first()
        with pytest.raises(Exception, match="append-only"), transaction.atomic():
            model.objects.filter(pk=row.pk).update(**{field: D(9) if field == "debit" else "x"})
        with pytest.raises(Exception, match="append-only"), transaction.atomic():
            model.objects.filter(pk=row.pk)._raw_delete("default")
    assert entry.pk


@pytest.mark.postgres
def test_postgres_deferred_trigger_checks_line_sum():
    with pytest.raises(Exception, match="not balanced"), transaction.atomic():
        e = JournalEntry.objects.create(
            entry_date=TODAY, source_key="pg", debit_total=D(5), credit_total=D(5)
        )
        acct = selectors.Account.objects.get(code="1010")
        JournalLine.objects.create(entry=e, account=acct, debit=D(5), credit=0)
        connection.check_constraints()


def test_post_is_idempotent_on_source_key():
    a = post([("1010", D(5), 0), ("4000", 0, D(5))], key="same")
    b = post([("1010", D(5), 0), ("4000", 0, D(5))], key="same")
    assert a.pk == b.pk and JournalEntry.objects.count() == 1


def test_reversal_cancels_and_cannot_repeat():
    client = client_for("finance")
    r = client.post(f"{API}/entries", {"entry_date": "2026-12-01", "memo": "m", "lines": [
        {"account": "1010", "debit": "50.00"}, {"account": "4000", "credit": "50.00"}]},
        format="json", HTTP_IDEMPOTENCY_KEY="m1")  # fmt: skip
    assert r.status_code == 201, r.content
    again = client.post(f"{API}/entries", {"entry_date": "2026-12-01", "memo": "m", "lines": [
        {"account": "1010", "debit": "50.00"}, {"account": "4000", "credit": "50.00"}]},
        format="json", HTTP_IDEMPOTENCY_KEY="m1")  # fmt: skip
    assert again.json()["id"] == r.json()["id"]
    rev = client.post(f"{API}/entries/{r.json()['id']}/reversal", {"reason": "oops"}, format="json")
    assert rev.status_code == 201 and rev.json()["reverses_id"] == r.json()["id"]
    assert contracts.account_balance("1010") == 0
    dup = client.post(f"{API}/entries/{r.json()['id']}/reversal", {"reason": "x"}, format="json")
    assert dup.status_code == 409 and dup.json()["code"] == "ENTRY_ALREADY_REVERSED"
    rr = client.post(f"{API}/entries/{rev.json()['id']}/reversal", {"reason": "x"}, format="json")
    assert rr.json()["code"] == "ENTRY_IS_REVERSAL"


def test_event_postings_and_reports():
    oid = uuid.uuid4()
    handlers.order_delivered(
        envelope("order.delivered", {"grand_total": "1000.00", "number": "N1"})
    )
    handlers.payment_captured(envelope("payment.succeeded", {"amount": "400.00", "order_id": oid}))
    handlers.cod_remitted(envelope("shipment.cod_remitted", {"amount": "600.00", "order_id": oid}))
    handlers.payment_refunded(
        envelope(
            "payment.refunded", {"refund_amount": "100.00", "method": "gateway", "order_id": oid}
        )
    )
    handlers.wallet_credited(envelope("wallet.credited", {"reason": "topup", "amount": "50.00"}))
    handlers.wallet_credited(envelope("wallet.credited", {"reason": "refund", "amount": "9.00"}))
    handlers.wallet_spent(
        envelope("wallet.debited", {"reason": "spend", "amount": "20.00", "reference": "o"})
    )
    assert JournalEntry.objects.count() == 6  # wallet refund credit is not posted twice
    tb = selectors.trial_balance(date.today())
    assert tb["total_debit"] == tb["total_credit"]
    assert selectors.account_balance("1100") == D("1000") - 400 - 600 - 20
    pnl = selectors.profit_and_loss(date(2020, 1, 1), date.today())
    assert (pnl["revenue"], pnl["net_profit"]) == (D("900.00"), D("900.00"))
    assert selectors.daily_cash(date.today())["closing"] == D("600.00") + 400 - 100 + 50


def test_pos_payment_clears_receivable_into_cash_or_card_clearing():
    handlers.order_delivered(envelope("order.delivered", {"grand_total": "500.00", "number": "P1"}))
    cash = envelope(
        "order.pos_paid", {"amount": "300.00", "number": "P1", "payment_method": "cash"}
    )
    handlers.pos_paid(cash)
    handlers.pos_paid(cash)  # direct redelivery: same source key, no second entry
    handlers.pos_paid(
        envelope("order.pos_paid", {"amount": "200.00", "number": "P1", "payment_method": "card"})
    )
    assert JournalEntry.objects.filter(memo__startswith="POS payment").count() == 2
    assert (selectors.account_balance("1010"), selectors.account_balance("1020")) == (300, 200)
    assert selectors.account_balance("1100") == 0
    tb = selectors.trial_balance(date.today())
    assert tb["total_debit"] == tb["total_credit"]


def test_outbox_delivery_posts_once():
    importlib.reload(handlers)  # other tests clear the subscriber registry
    with transaction.atomic():
        publish_event("order.delivered", 1, "order", uuid.uuid4(),
                      {"grand_total": D("80.00"), "number": "N2"})  # fmt: skip
    relay_pending()
    relay_pending()
    assert JournalEntry.objects.filter(memo="Sale: order N2").count() == 1


def test_payroll_expense_purchase_flow():
    client = client_for("finance")
    emp = client.post(
        f"{API}/employees", {"code": "E1", "name": "A", "monthly_salary": "30000.00"}, format="json"
    )
    assert emp.status_code == 201, emp.content
    eid = emp.json()["id"]
    stale = client.patch(
        f"{API}/employees/{eid}", {"position": "x"}, format="json", HTTP_IF_MATCH='"9"'
    )
    assert stale.status_code == 412
    ok = client.patch(
        f"{API}/employees/{eid}", {"position": "x"}, format="json", HTTP_IF_MATCH='"1"'
    )
    assert ok.status_code == 200
    run = client.post(
        f"{API}/payroll-runs",
        {"month": "2026-12-15", "deductions": {eid: "1000.00"}},
        format="json",
    )
    assert run.status_code == 201 and run.json()["net_total"] == "29000.00", run.content
    assert (
        client.post(f"{API}/payroll-runs", {"month": "2026-12-01"}, format="json").status_code
        == 409
    )
    assert selectors.account_balance("2100") == D("29000.00")
    v = client.post(f"{API}/vendors", {"name": "V"}, format="json").json()
    assert (
        client.post(
            f"{API}/purchases",
            {"vendor_id": v["id"], "purchased_on": "2026-12-02", "total": "500.00"},
            format="json",
        ).status_code
        == 201
    )
    assert selectors.account_balance("2000") == D("500.00")
    e = client.post(
        f"{API}/expenses",
        {"spent_on": "2026-12-02", "account": "5200", "amount": "70.00"},
        format="json",
    )
    assert e.status_code == 201
    assert (
        client.post(
            f"{API}/expenses",
            {"spent_on": "2026-12-02", "account": "1010", "amount": "70.00"},
            format="json",
        ).json()["code"]
        == "NOT_AN_EXPENSE_ACCOUNT"
    )
    assert client.get(f"{API}/reports/trial-balance").status_code == 200
    assert (
        client.get(f"{API}/reports/profit-loss?start=2026-12-01&end=2026-12-31").json()["expenses"]
        == "30070.00"
    )
    assert client.get(f"{API}/reports/daily-cash?date=2026-12-02").status_code == 200
    assert client.get(f"{API}/entries").status_code == 200


@pytest.mark.parametrize("role", ["customer", "manager", "support", None])
def test_only_finance_and_admin(role):
    client = client_for(role)
    assert client.get(f"{API}/accounts").status_code in (401, 403)
    assert client.get(f"{API}/reports/trial-balance").status_code in (401, 403)
    assert client_for("admin").get(f"{API}/accounts").status_code == 200
