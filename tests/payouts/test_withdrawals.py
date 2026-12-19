import importlib
from decimal import Decimal

import pytest

from apps.accounting import handlers as accounting_handlers
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import relay_pending
from apps.wallet import contracts as wallet
from apps.wallet import services as wallet_services
from apps.wallet.models import LedgerEntry
from tests.payouts.conftest import Person, fund

pytestmark = pytest.mark.django_db

REQ = {"amount": "400.00", "method": "bkash", "account_name": "Karim", "account_ref": "01712345678"}


def request_wd(customer, **over):
    return customer.post("/withdrawals", {**REQ, **over})


def test_request_holds_funds_so_they_cannot_be_spent_twice(customer):
    fund(customer, "1000.00")
    r = request_wd(customer)
    assert r.status_code == 201, r.content
    assert r.json()["status"] == "requested"
    b = wallet.balance(customer.id)
    assert (b.balance, b.held, b.available) == (
        Decimal("1000.00"),
        Decimal("400.00"),
        Decimal("600.00"),
    )
    with pytest.raises(ApiError) as e:  # the held part cannot be spent
        wallet_services.debit(customer.id, Money.of("700"), "spend", "x", "spend1")
    assert e.value.code == "INSUFFICIENT_WALLET_BALANCE"
    # a second request that exceeds what is still available is refused, and leaves no row
    r = request_wd(customer, amount="700.00")
    assert (r.status_code, r.json()["code"]) == (409, "INSUFFICIENT_WALLET_BALANCE")
    assert customer.get("/withdrawals").json()["results"].__len__() == 1


def test_validation_limits_and_idempotency(customer):
    fund(customer, "1000.00")
    assert request_wd(customer, amount="50.00").json()["code"] == "INVALID_AMOUNT"
    assert request_wd(customer, method="cash").status_code == 400
    assert request_wd(customer, account_ref="123").status_code == 400
    a = customer.post("/withdrawals", REQ, key="w1")
    b = customer.post("/withdrawals", REQ, key="w1")
    assert a.json()["id"] == b.json()["id"]
    assert wallet.balance(customer.id).held == Decimal("400.00")


def test_customer_scoping(customer):
    fund(customer)
    wd = request_wd(customer).json()
    other = Person("customer")
    assert other.get(f"/withdrawals/{wd['id']}").status_code == 404
    assert other.post(f"/withdrawals/{wd['id']}/cancel").status_code == 404
    assert other.get("/withdrawals").json()["results"] == []
    assert customer.get("/payouts/withdrawals").status_code == 403
    assert customer.post(f"/payouts/withdrawals/{wd['id']}/approve", {}).status_code == 403
    assert customer.get(f"/withdrawals/{wd['id']}").json()["history"][0]["to_status"] == "requested"


def test_cancel_own_releases_hold(customer):
    fund(customer)
    wd = request_wd(customer).json()
    r = customer.post(f"/withdrawals/{wd['id']}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert wallet.balance(customer.id).held == Decimal("0.00")
    assert customer.post(f"/withdrawals/{wd['id']}/cancel").status_code == 200  # idempotent


def test_reject_needs_reason_and_releases_hold(customer, maker):
    fund(customer)
    wd = request_wd(customer).json()
    url = f"/payouts/withdrawals/{wd['id']}/reject"
    assert maker.post(url, {"reason": ""}).status_code == 400
    r = maker.post(url, {"reason": "Name mismatch"})
    assert r.status_code == 200 and r.json()["decision_reason"] == "Name mismatch"
    assert wallet.balance(customer.id).held == Decimal("0.00")
    assert customer.post(f"/withdrawals/{wd['id']}/cancel").status_code == 409


def test_paid_withdrawal_captures_hold_and_posts_accounting(customer, maker, checker):
    importlib.reload(accounting_handlers)  # other tests clear the subscriber registry
    fund(customer, "1000.00")
    wd = request_wd(customer).json()
    r = maker.post(f"/payouts/withdrawals/{wd['id']}/approve", {})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    batches = maker.get("/payouts/batches").json()["results"]
    assert len(batches) == 1 and batches[0]["source"] == "withdrawals"
    bid = batches[0]["id"]
    # approved withdrawals are no longer cancellable by the customer
    assert customer.post(f"/withdrawals/{wd['id']}/cancel").status_code == 409

    assert maker.post(f"/payouts/batches/{bid}/submit").status_code == 200
    assert checker.post(f"/payouts/batches/{bid}/approve").status_code == 200
    assert checker.post(f"/payouts/batches/{bid}/process", {}).status_code == 200
    item = checker.get(f"/payouts/batches/{bid}").json()["items"][0]
    assert (item["purpose"], item["reference"]) == ("customer_withdrawal", wd["number"])
    assert (
        checker.post(f"/payouts/items/{item['id']}/mark-paid", {"txn_ref": "BK-1"}).status_code
        == 200
    )
    checker.post(f"/payouts/items/{item['id']}/mark-paid", {"txn_ref": "BK-1"})  # replay

    b = wallet.balance(customer.id)
    assert (b.balance, b.held) == (Decimal("600.00"), Decimal("0.00"))
    assert wallet_services.reconcile(customer.id)
    debit = LedgerEntry.objects.get(wallet__user_id=customer.id, kind="debit")
    assert (debit.reason, debit.amount) == ("withdrawal", Decimal("400.00"))
    got = customer.get(f"/withdrawals/{wd['id']}").json()
    assert (got["status"], got["txn_ref"]) == ("paid", "BK-1")
    assert [h["to_status"] for h in got["history"]] == ["requested", "approved", "paid"]

    relay_pending()
    relay_pending()
    from apps.accounting import selectors

    # The 1000 top-up is a liability; the payout debits 2300 by 400 and credits cash 1010, once
    # (the wallet.debited "withdrawal" event is deliberately not posted a second time).
    assert selectors.account_balance("2300") == Decimal("600.00")
    assert selectors.account_balance("1010") == Decimal("-400.00")


def test_failed_payout_releases_hold_and_customer_keeps_funds(customer, maker, checker):
    fund(customer)
    wd = request_wd(customer).json()
    maker.post(f"/payouts/withdrawals/{wd['id']}/approve", {})
    bid = maker.get("/payouts/batches").json()["results"][0]["id"]
    maker.post(f"/payouts/batches/{bid}/submit")
    checker.post(f"/payouts/batches/{bid}/approve")
    checker.post(f"/payouts/batches/{bid}/process", {})
    item = checker.get(f"/payouts/batches/{bid}").json()["items"][0]
    r = checker.post(f"/payouts/items/{item['id']}/mark-failed", {"reason": "wallet closed"})
    assert r.status_code == 200
    b = wallet.balance(customer.id)
    assert (b.balance, b.held) == (Decimal("1000.00"), Decimal("0.00"))
    assert customer.get(f"/withdrawals/{wd['id']}").json()["status"] == "failed"
    assert checker.get(f"/payouts/batches/{bid}").json()["status"] == "failed"
    assert (
        checker.post(f"/payouts/items/{item['id']}/mark-paid", {"txn_ref": "late"}).status_code
        == 409
    )


def test_cancelling_a_batch_returns_withdrawals_to_the_queue_with_hold(customer, maker):
    fund(customer)
    wd = request_wd(customer).json()
    maker.post(f"/payouts/withdrawals/{wd['id']}/approve", {})
    bid = maker.get("/payouts/batches").json()["results"][0]["id"]
    assert maker.post(f"/payouts/batches/{bid}/cancel", {"reason": "redo"}).status_code == 200
    got = customer.get(f"/withdrawals/{wd['id']}").json()
    assert got["status"] == "requested"
    assert wallet.balance(customer.id).held == Decimal("400.00")
    # it can be batched again (the live-item unique rule allows it) and then rejected
    r = maker.post(f"/payouts/withdrawals/{wd['id']}/approve", {})
    assert r.status_code == 200
    assert maker.get("/payouts/batches", status="draft").json()["results"]


def test_approve_into_existing_draft_batch_updates_totals(customer, maker):
    fund(customer)
    wd = request_wd(customer).json()
    from tests.payouts.conftest import make_batch

    b = make_batch(maker)
    r = maker.post(f"/payouts/withdrawals/{wd['id']}/approve", {"batch_id": b["id"]})
    assert r.status_code == 200
    detail = maker.get(f"/payouts/batches/{b['id']}").json()
    assert detail["item_count"] == 3 and detail["total_amount"] == "2400.50"
    assert detail["items"][-1]["line_no"] == 3
    # a submitted batch is closed for additions
    maker.post(f"/payouts/batches/{b['id']}/submit")
    wd2 = request_wd(customer, amount="100.00").json()
    r = maker.post(f"/payouts/withdrawals/{wd2['id']}/approve", {"batch_id": b["id"]})
    assert r.status_code == 409


def test_open_request_limit(customer):
    fund(customer, "10000.00")
    for _ in range(5):
        assert request_wd(customer, amount="100.00").status_code == 201
    assert request_wd(customer, amount="100.00").json()["code"] == "WITHDRAWAL_LIMIT_REACHED"


def test_withdrawal_decisions_email_the_customer(customer, maker, checker):
    from apps.identity.models import User
    from apps.notifications import handlers
    from apps.notifications.models import Notification

    importlib.reload(handlers)  # other tests clear the subscriber registry
    User.objects.filter(pk=customer.id).update(email="wd@example.com")
    fund(customer, "2000.00")
    rejected = request_wd(customer).json()
    maker.post(f"/payouts/withdrawals/{rejected['id']}/reject", {"reason": "Name mismatch"})
    paid = request_wd(customer).json()
    failing = request_wd(customer, amount="100.00").json()
    assert maker.post(f"/payouts/withdrawals/{paid['id']}/approve", {}).status_code == 200
    bid = maker.get("/payouts/batches").json()["results"][0]["id"]
    approve = maker.post(f"/payouts/withdrawals/{failing['id']}/approve", {"batch_id": bid})
    assert approve.status_code == 200
    maker.post(f"/payouts/batches/{bid}/submit")
    checker.post(f"/payouts/batches/{bid}/approve")
    checker.post(f"/payouts/batches/{bid}/process", {})
    items = {i["reference"]: i for i in checker.get(f"/payouts/batches/{bid}").json()["items"]}
    checker.post(f"/payouts/items/{items[paid['number']]['id']}/mark-paid", {"txn_ref": "BK-9"})
    checker.post(
        f"/payouts/items/{items[failing['number']]['id']}/mark-failed", {"reason": "wallet closed"}
    )
    relay_pending()
    relay_pending()  # redelivery never sends twice
    mails = {n.template: n for n in Notification.objects.filter(to_email="wd@example.com")}
    assert {
        "withdrawal_approved",
        "withdrawal_rejected",
        "withdrawal_paid",
        "withdrawal_failed",
    } <= set(mails)
    assert Notification.objects.filter(template="withdrawal_approved").count() == 2
    assert "Name mismatch" in mails["withdrawal_rejected"].body_text
    assert "BK-9" in mails["withdrawal_paid"].body_text
    assert "wallet closed" in mails["withdrawal_failed"].body_text
    assert paid["number"] in mails["withdrawal_paid"].body_text
