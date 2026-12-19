import importlib
from decimal import Decimal

import pytest

from apps.accounting import handlers as accounting_handlers
from apps.accounting.models import JournalEntry
from apps.kernel.outbox import OutboxEvent, relay_pending
from apps.payouts.models import PayoutStatusHistory
from tests.payouts.conftest import (
    ITEM,
    Person,
    approved_batch,
    make_batch,
    processing_batch,
)

pytestmark = pytest.mark.django_db


def test_create_batch_totals_and_validation_errors(maker):
    b = make_batch(maker)
    assert b["status"] == "draft"
    assert b["total_amount"] == "2000.50" and b["item_count"] == 2
    assert [i["line_no"] for i in b["items"]] == [1, 2]
    assert b["counts"] == {"pending": 2, "paid": 0, "failed": 0, "cancelled": 0}

    bad = {**ITEM, "method": "bkash", "account_ref": "12345", "purpose": "customer_withdrawal"}
    r = maker.post("/payouts/batches", {"name": "x", "items": [ITEM, bad]})
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "PAYOUT_ITEMS_INVALID"
    fields = {(e["row"], e["field"]) for e in body["errors"]}
    assert fields == {(2, "account_ref"), (2, "purpose")}


def test_roles_manager_reads_customer_blocked(maker):
    b = make_batch(maker)
    manager = Person("manager")
    assert manager.get(f"/payouts/batches/{b['id']}").status_code == 200
    assert manager.post("/payouts/batches", {"name": "n", "items": [ITEM]}).status_code == 403
    assert Person("customer").get("/payouts/batches").status_code == 403
    assert Person("customer").post(f"/payouts/batches/{b['id']}/approve").status_code == 403


def test_maker_checker_and_full_flow_with_idempotent_paid(maker, checker):
    b = make_batch(maker)
    url = f"/payouts/batches/{b['id']}"
    assert maker.post(f"{url}/approve").status_code == 409  # still a draft
    assert maker.post(f"{url}/submit").status_code == 200
    r = maker.post(f"{url}/approve")
    assert (r.status_code, r.json()["code"]) == (403, "PAYOUT_MAKER_CHECKER")
    assert checker.post(f"{url}/approve").status_code == 200
    # the checker submitted nothing, but a submitter who is not the creator is also barred
    assert checker.post(f"{url}/process", {"provider": "manual"}).status_code == 200

    items = checker.get(url).json()["items"]
    first, second = items
    paid = checker.post(f"/payouts/items/{first['id']}/mark-paid", {"txn_ref": "TXN-1"})
    assert paid.status_code == 200 and paid.json()["status"] == "paid"
    # same reference again (new idempotency key): no-op; other reference: conflict
    again = checker.post(f"/payouts/items/{first['id']}/mark-paid", {"txn_ref": "TXN-1"})
    assert again.status_code == 200
    clash = checker.post(f"/payouts/items/{first['id']}/mark-paid", {"txn_ref": "TXN-2"})
    assert (clash.status_code, clash.json()["code"]) == (409, "PAYOUT_ITEM_ALREADY_PAID")
    assert checker.get(url).json()["status"] == "processing"

    failed = checker.post(f"/payouts/items/{second['id']}/mark-failed", {"reason": "bad account"})
    assert failed.status_code == 200 and failed.json()["status"] == "failed"
    detail = checker.get(url).json()
    assert detail["status"] == "paid"  # something was paid; the failed item is listed
    assert detail["counts"] == {"pending": 0, "paid": 1, "failed": 1, "cancelled": 0}
    states = [h["to_status"] for h in detail["history"] if h["item_id"] is None]
    assert states == ["draft", "submitted", "approved", "processing", "paid"]
    assert PayoutStatusHistory.objects.filter(item_id=first["id"], to_status="paid").count() == 1
    assert OutboxEvent.objects.filter(type="payout.item_paid").count() == 1


def test_replayed_request_returns_stored_response(maker):
    b = make_batch(maker)
    first = maker.post(f"/payouts/batches/{b['id']}/submit", key="same")
    again = maker.post(f"/payouts/batches/{b['id']}/submit", key="same")
    assert first.status_code == again.status_code == 200
    assert maker.post(f"/payouts/batches/{b['id']}/submit").status_code == 409


def test_mark_paid_needs_processing_and_batch_mark_paid(maker, checker):
    b = approved_batch(maker, checker)
    item = maker.get(f"/payouts/batches/{b['id']}").json()["items"][0]
    r = maker.post(f"/payouts/items/{item['id']}/mark-paid", {"txn_ref": "X"})
    assert (r.status_code, r.json()["code"]) == (409, "PAYOUT_BATCH_INVALID_STATE")
    maker.post(f"/payouts/batches/{b['id']}/process", {})
    r = maker.post(f"/payouts/batches/{b['id']}/mark-paid", {"txn_ref": "BANK-BATCH-9"})
    assert r.status_code == 200 and r.json()["status"] == "paid"
    assert r.json()["counts"]["paid"] == 2
    # replay with the same reference is fine, a different one is rejected
    assert (
        maker.post(f"/payouts/batches/{b['id']}/mark-paid", {"txn_ref": "BANK-BATCH-9"}).status_code
        == 200
    )
    assert (
        maker.post(f"/payouts/batches/{b['id']}/mark-paid", {"txn_ref": "OTHER"}).status_code == 409
    )


def test_cancel_batch(maker, checker):
    b = approved_batch(maker, checker)
    assert maker.post(f"/payouts/batches/{b['id']}/cancel", {"reason": ""}).status_code == 400
    r = maker.post(f"/payouts/batches/{b['id']}/cancel", {"reason": "wrong month"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert {i["status"] for i in r.json()["items"]} == {"cancelled"}
    # cannot process or pay a cancelled batch
    assert maker.post(f"/payouts/batches/{b['id']}/process", {}).status_code == 409


def test_provider_gateway_is_disabled_without_config(maker, checker):
    b = approved_batch(maker, checker)
    r = maker.post(f"/payouts/batches/{b['id']}/process", {"provider": "gateway"})
    assert (r.status_code, r.json()["code"]) == (503, "PAYOUT_PROVIDER_NOT_CONFIGURED")
    assert maker.get(f"/payouts/batches/{b['id']}").json()["status"] == "approved"


def test_gateway_stub_never_moves_money_even_when_configured(maker, checker, settings):
    settings.PAYOUT_GATEWAY_BASE_URL = "https://gw.example"
    settings.PAYOUT_GATEWAY_API_KEY = "k"
    b = approved_batch(maker, checker)
    r = maker.post(f"/payouts/batches/{b['id']}/process", {"provider": "gateway"})
    assert (r.status_code, r.json()["code"]) == (501, "PAYOUT_PROVIDER_NOT_IMPLEMENTED")


def test_paid_items_post_to_accounting_once(maker, checker):
    importlib.reload(accounting_handlers)  # other tests clear the subscriber registry
    b = processing_batch(maker, checker)
    maker.post(f"/payouts/batches/{b['id']}/mark-paid", {"txn_ref": "T1"})
    relay_pending()
    relay_pending()
    entries = JournalEntry.objects.filter(memo__startswith="Payout ")
    assert entries.count() == 2
    from apps.accounting import selectors

    # Vendor 1500.00 debits payables and employee 500.50 debits salaries payable (liabilities show
    # negative here: nothing was owed yet); cash is credited.
    assert selectors.account_balance("2000") == Decimal("-1500.00")
    assert selectors.account_balance("2100") == Decimal("-500.50")
    assert selectors.account_balance("1010") == Decimal("-2000.50")


def test_history_is_append_only(maker):
    from django.db import DatabaseError, transaction

    make_batch(maker)
    row = PayoutStatusHistory.objects.first()
    with pytest.raises(DatabaseError), transaction.atomic():
        PayoutStatusHistory.objects.filter(pk=row.pk).update(note="tampered")
    with pytest.raises(DatabaseError), transaction.atomic():
        row.delete()
