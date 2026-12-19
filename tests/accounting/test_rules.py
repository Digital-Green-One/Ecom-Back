# ruff: noqa: E501
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from apps.accounting import handlers, rules, selectors
from apps.accounting.default_rules import DEFAULT_RULES
from apps.accounting.models import JournalEntry, PostingRule
from apps.kernel.errors import ApiError
from apps.kernel.events import EventEnvelope
from apps.kernel.outbox import InboxEvent, OutboxEvent, publish_event, relay_pending
from tests.accounting.test_accounting import envelope
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/accounting/posting-rules"


def lines_of(entry):
    return sorted(
        (ln.account.code, ln.debit, ln.credit) for ln in entry.lines.select_related("account")
    )


def run(handler, type_, payload):
    ev = envelope(type_, payload)
    handler(ev)
    return JournalEntry.objects.filter(source_key=f"event:{ev.id}").first()


def test_default_rules_seeded_and_active():
    assert PostingRule.objects.filter(active=True).count() == len(DEFAULT_RULES)
    assert PostingRule.objects.get(rule_key="order.delivered.sale").lines.count() == 3


def test_default_rules_reproduce_the_old_postings():
    sale = run(handlers.order_delivered, "order.delivered", {"grand_total": "1150.00", "vat_total": "150.00", "number": "N"})  # fmt: skip
    assert lines_of(sale) == [("1100", D(1150), 0), ("2200", 0, D(150)), ("4000", 0, D(1000))]
    assert sale.memo == "Sale: order N"
    pay = run(handlers.payment_captured, "payment.succeeded", {"amount": "40.00", "order_id": "o"})
    assert lines_of(pay) == [("1020", D(40), 0), ("1100", 0, D(40))]
    wallet = run(handlers.payment_refunded, "payment.refunded", {"refund_amount": "5.00", "method": "wallet", "order_id": "o"})  # fmt: skip
    assert lines_of(wallet) == [("2300", 0, D(5)), ("4100", D(5), 0)]
    gw = run(handlers.payment_refunded, "payment.refunded", {"refund_amount": "6.00", "method": "gateway", "order_id": "o"})  # fmt: skip
    assert lines_of(gw) == [("1020", 0, D(6)), ("4100", D(6), 0)]
    card = run(handlers.pos_paid, "order.pos_paid", {"amount": "7.00", "number": "P", "payment_method": "card"})  # fmt: skip
    assert lines_of(card)[0][0] == "1020" and card.memo == "POS payment (card): order P"
    cash = run(handlers.pos_paid, "order.pos_paid", {"amount": "7.00", "number": "P", "payment_method": "cash"})  # fmt: skip
    assert lines_of(cash)[0][0] == "1010"
    for purpose, debit in (("vendor", "2000"), ("employee", "2100"), ("customer_withdrawal", "2300"), ("refund", "4100")):  # fmt: skip
        e = run(handlers.payout_paid, "payout.item_paid", {"purpose": purpose, "amount": "3.00", "batch_number": "B1"})  # fmt: skip
        assert (debit, D(3), 0) in lines_of(e) and e.memo == f"Payout {purpose} B1"


def test_intentional_skips_are_not_errors():
    assert run(handlers.wallet_credited, "wallet.credited", {"reason": "refund", "amount": "9.00"}) is None  # fmt: skip
    assert run(handlers.wallet_spent, "wallet.debited", {"reason": "withdrawal", "amount": "9.00", "reference": "r"}) is None  # fmt: skip
    assert run(handlers.order_delivered, "order.delivered", {"grand_total": "0.00", "number": "Z"}) is None  # fmt: skip


def test_missing_rule_is_a_recorded_failure_not_a_skip():
    PostingRule.objects.filter(event_type="order.delivered").update(active=False)
    with pytest.raises(ApiError) as e:
        handlers.order_delivered(envelope("order.delivered", {"grand_total": "5.00", "number": "M"}))  # fmt: skip
    assert e.value.code == "POSTING_RULE_MISSING"
    with pytest.raises(ApiError) as e:  # strict type: unknown purpose
        handlers.payout_paid(envelope("payout.item_paid", {"purpose": "alien", "amount": "1.00"}))
    assert e.value.code == "POSTING_RULE_MISSING"


def test_inbox_records_posting_rule_missing_and_retries_after_fix():
    import importlib

    importlib.reload(handlers)
    PostingRule.objects.filter(event_type="order.delivered").update(active=False)
    from django.db import transaction

    with transaction.atomic():
        publish_event("order.delivered", 1, "order", uuid.uuid4(), {"grand_total": D("80.00"), "number": "R1"})  # fmt: skip
    relay_pending()
    ob = OutboxEvent.objects.get(type="order.delivered")
    assert "POSTING_RULE_MISSING" in ob.last_error and ob.status != "published"
    assert not JournalEntry.objects.filter(memo="Sale: order R1").exists()
    PostingRule.objects.filter(rule_key="order.delivered.sale", version=1).update(active=True)
    OutboxEvent.objects.filter(pk=ob.pk).update(next_attempt_at=datetime(2000, 1, 1, tzinfo=UTC))
    relay_pending()
    assert JournalEntry.objects.filter(memo="Sale: order R1").count() == 1
    assert InboxEvent.objects.exists()


def test_validation_rejects_unbalanced_and_non_allowlisted():
    def line(side, source, role="cash"):
        return {"side": side, "account_role": role, "account_id": None, "amount_source": source}

    ok = [line("debit", "total", "receivable"), line("credit", "net", "sales_revenue"), line("credit", "vat", "vat_payable")]  # fmt: skip
    rules.validate_definition("order.delivered", {}, ok)
    for bad_lines, code in (
        ([line("debit", "total"), line("credit", "net")], "POSTING_RULE_UNBALANCED"),
        ([line("debit", "total"), line("credit", "eval(1)")], "INVALID_POSTING_RULE"),
        ([line("debit", "total")], "INVALID_POSTING_RULE"),
        ([line("debit", "total", ""), line("credit", "total")], "INVALID_POSTING_RULE"),
    ):
        with pytest.raises(ApiError) as e:
            rules.validate_definition("order.delivered", {}, bad_lines)
        assert e.value.code == code
    with pytest.raises(ApiError):
        rules.validate_definition("order.delivered", {"__class__": "x"}, ok)
    with pytest.raises(ApiError):
        rules.validate_definition("order.delivered", {}, ok, "{number.__class__}")


def test_api_edit_creates_new_version_for_new_events_only_with_preview():
    c = client_for("finance")
    listing = c.get(API).json()
    assert len(listing) == len(DEFAULT_RULES) and all(r["version"] == 1 for r in listing)
    old = run(handlers.pos_paid, "order.pos_paid", {"amount": "10.00", "number": "A", "payment_method": "cash"})  # fmt: skip
    cur = c.get(f"{API}/order.pos_paid.cash").json()[0]
    body = {
        "priority": 100, "conditions": {}, "description": "till to bank", "memo_template": "POS {number}",
        "lines": [{"side": "debit", "account_role": "gateway_clearing", "amount_source": "total"},
                  {"side": "credit", "account_role": "receivable", "amount_source": "total"}],
    }  # fmt: skip
    prev = c.post(f"{API}/preview", {"event_type": "order.pos_paid", "payload": {"amount": "10.00", "number": "A", "payment_method": "cash"}, "draft": body}, format="json")  # fmt: skip
    assert prev.status_code == 200 and prev.json()["lines"][0]["account"] == "1020", prev.content
    assert JournalEntry.objects.count() == 1  # a dry run writes nothing
    r = c.put(f"{API}/order.pos_paid.cash", body, format="json")
    assert r.status_code == 200 and r.json()["version"] == cur["version"] + 1
    hist = c.get(f"{API}/order.pos_paid.cash").json()
    assert [h["version"] for h in hist] == [2, 1] and [h["active"] for h in hist] == [True, False]
    new = run(handlers.pos_paid, "order.pos_paid", {"amount": "10.00", "number": "B", "payment_method": "cash"})  # fmt: skip
    assert lines_of(new)[0][0] == "1020" and new.memo == "POS B"
    assert lines_of(old)[0][0] == "1010"  # earlier postings keep their lines
    pv = c.post(f"{API}/preview", {"event_type": "order.delivered", "payload": {"grand_total": "230.00", "vat_total": "30.00"}}, format="json").json()  # fmt: skip
    assert pv["matched"] and pv["total_debit"] == pv["total_credit"] == "230.00"
    assert selectors.account_balance("1020") == D("10.00")


def test_api_create_validation_roles_and_schema():
    c = client_for("finance")
    body = {"rule_key": "custom.sale", "event_type": "order.delivered", "priority": 5,
            "conditions": {"channel": "pos"},
            "lines": [{"side": "debit", "account_role": "cash", "amount_source": "total"},
                      {"side": "credit", "account_role": "sales_revenue", "amount_source": "total"}]}  # fmt: skip
    assert c.post(API, body, format="json").status_code == 201
    assert c.post(API, body, format="json").json()["code"] == "POSTING_RULE_EXISTS"
    bad = {**body, "rule_key": "custom.two", "lines": [body["lines"][0], {**body["lines"][1], "amount_source": "net"}]}  # fmt: skip
    assert c.post(API, bad, format="json").json()["code"] == "POSTING_RULE_UNBALANCED"
    assert c.get(f"{API}/nope.nothing").status_code == 404
    sch = c.get(f"{API}/schema").json()
    assert (
        "net" in next(e for e in sch["events"] if e["event_type"] == "order.delivered")["sources"]
    )
    # the more specific rule wins for pos sales
    sale = run(handlers.order_delivered, "order.delivered", {"grand_total": "50.00", "number": "Q", "channel": "pos"})  # fmt: skip
    assert lines_of(sale) == [("1010", D(50), 0), ("4000", 0, D(50))]
    assert client_for("manager").get(API).status_code == 403
    assert replace and EventEnvelope
