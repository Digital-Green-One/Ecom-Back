"""Manual top-up requests: staff approval posts exactly one ledger credit; nothing else does."""

import itertools
import uuid
from decimal import Decimal

import pytest

from apps.audit.models import AuditLog
from apps.kernel.money import Money
from apps.kernel.outbox import OutboxEvent
from apps.wallet import contracts, services
from apps.wallet.models import LedgerEntry, TopUpRequest
from tests.catalog.conftest import client_for
from tests.wallet.test_wallet import api, user

pytestmark = pytest.mark.django_db
URL = "/api/v1/wallet/topups"
_k = itertools.count(1)


def key():
    return {"HTTP_IDEMPOTENCY_KEY": f"tk-{next(_k)}-{uuid.uuid4().hex[:8]}"}


def body(**kw):
    return {"amount": "500.00", "method": "bkash", "reference": "8N7A6D5E", **kw}


def request_topup(c, **kw):
    r = c.post(URL, body(**kw), format="json", **key())
    assert r.status_code == 201, r.content
    return r.json()


def decide(c, tid, verb, payload=None, **kw):
    return c.post(f"{URL}/{tid}/{verb}", payload or {}, format="json", **(kw or key()))


def test_submit_requires_idempotency_key_and_replays():
    c = api(user())
    assert c.post(URL, body(), format="json").status_code == 400
    h = key()
    a = c.post(URL, body(), format="json", **h).json()
    b = c.post(URL, body(), format="json", **h).json()
    assert a["id"] == b["id"] and a["status"] == "pending"
    assert TopUpRequest.objects.count() == 1


def test_submit_is_customer_only_and_validated():
    assert client_for("finance").post(URL, body(), format="json", **key()).status_code == 403
    assert client_for(None).post(URL, body(), format="json", **key()).status_code == 401
    c = api(user())
    r = c.post(URL, {"amount": "500", "method": "bkash"}, format="json", **key())
    assert r.status_code == 400  # needs a reference or a proof
    r = c.post(URL, body(amount="1.00"), format="json", **key())
    assert (r.status_code, r.json()["code"]) == (400, "TOPUP_AMOUNT_OUT_OF_RANGE")
    r = c.post(URL, body(reference="", proof_url="javascript:alert(1)"), format="json", **key())
    assert r.status_code == 400
    ok = c.post(
        URL, body(reference="", proof_url="https://img.example/slip.png"), format="json", **key()
    )
    assert ok.status_code == 201


def test_same_payment_reference_cannot_be_claimed_twice_until_rejected():
    a, b = api(user()), api(user())
    first = request_topup(a)
    r = b.post(URL, body(reference=" 8n7a6d5e "), format="json", **key())
    assert (r.status_code, r.json()["code"]) == (409, "TOPUP_REFERENCE_USED")
    staff = client_for("finance")
    assert (
        decide(staff, first["id"], "reject", {"reason": "not found in our bKash"}).status_code
        == 200
    )
    assert b.post(URL, body(), format="json", **key()).status_code == 201


def test_pending_cap():
    c = api(user())
    for i in range(services.TOPUP_MAX_PENDING):
        request_topup(c, reference=f"REF{i}")
    r = c.post(URL, body(reference="REFX"), format="json", **key())
    assert (r.status_code, r.json()["code"]) == (409, "TOPUP_TOO_MANY_PENDING")


def test_visibility_is_scoped_and_cross_scope_is_404():
    owner, stranger = user(), user()
    c, other = api(owner), api(stranger)
    t = request_topup(c)
    assert other.get(f"{URL}/{t['id']}").status_code == 404
    assert other.get(URL).json()["results"] == []
    assert [x["id"] for x in c.get(URL).json()["results"]] == [t["id"]]
    s = client_for("support")
    assert s.get(f"{URL}/{t['id']}").status_code == 200
    assert s.get(f"{URL}?status=pending&user_id={owner.id}").json()["results"][0]["id"] == t["id"]
    assert other.get(f"{URL}?user_id={owner.id}").json()["results"] == []  # customers stay pinned


def test_approval_credits_once_through_the_ledger_even_with_different_keys():
    u = user()
    t = request_topup(api(u))
    f1, f2 = client_for("finance"), client_for("admin")
    r1 = decide(f1, t["id"], "approve")
    r2 = decide(f2, t["id"], "approve")  # a second staff member, another key
    assert r1.status_code == r2.status_code == 200
    assert r1.json()["status"] == "approved" and r1.json()["entry_id"] == r2.json()["entry_id"]
    entries = LedgerEntry.objects.filter(wallet__user_id=u.id)
    assert entries.count() == 1
    e = entries.get()
    assert (e.kind, e.reason, e.amount, str(e.pk)) == (
        "credit",
        "topup",
        Decimal("500.00"),
        r1.json()["entry_id"],
    )
    assert contracts.balance(u.id).balance == Decimal("500.00") and services.reconcile(u.id)
    assert AuditLog.objects.filter(action="wallet.topup.approved", entity_id=t["id"]).count() == 1
    types = set(OutboxEvent.objects.values_list("type", flat=True))
    assert {"wallet.credited", "wallet.topup.approved"} <= types  # accounting books wallet.credited


def test_approval_can_credit_a_different_amount_and_needs_finance():
    u = user()
    t = request_topup(api(u))
    assert decide(client_for("manager"), t["id"], "approve").status_code == 403
    assert decide(api(u), t["id"], "approve").status_code == 403
    r = decide(
        client_for("finance"), t["id"], "approve", {"approved_amount": "450.00", "note": "short"}
    )
    assert r.json()["approved_amount"] == "450.00"
    assert contracts.balance(u.id).balance == Decimal("450.00")
    assert decide(client_for("finance"), uuid.uuid4(), "approve").status_code == 404


def test_reject_needs_reason_and_cannot_follow_an_approval():
    u = user()
    t = request_topup(api(u))
    f = client_for("finance")
    assert decide(f, t["id"], "reject", {}).status_code == 400
    r = decide(f, t["id"], "reject", {"reason": "no matching deposit"})
    assert r.json()["status"] == "rejected" and r.json()["decision_note"] == "no matching deposit"
    r = decide(f, t["id"], "approve")
    assert (r.status_code, r.json()["code"]) == (409, "TOPUP_NOT_PENDING")
    assert not LedgerEntry.objects.filter(wallet__user_id=u.id).exists()
    t2 = request_topup(api(u), reference="OTHER1")
    decide(f, t2["id"], "approve")
    r = decide(f, t2["id"], "reject", {"reason": "oops"})
    assert (r.status_code, r.json()["code"]) == (409, "TOPUP_NOT_PENDING")
    assert "wallet.topup.rejected" in set(OutboxEvent.objects.values_list("type", flat=True))


def test_customer_can_cancel_own_pending_request_only():
    c, other = api(user()), api(user())
    t = request_topup(c)
    assert decide(other, t["id"], "cancel").status_code == 404
    assert decide(c, t["id"], "cancel").json()["status"] == "cancelled"
    r = decide(client_for("finance"), t["id"], "approve")
    assert r.status_code == 409


def test_accounts_overview_and_entry_detail():
    rich, poor = user(), user()
    services.credit(rich.id, Money.of("900"), "topup", "t", "a1")
    services.credit(poor.id, Money.of("5"), "topup", "t", "a2")
    f = client_for("finance")
    rows = f.get("/api/v1/wallet/accounts").json()["results"]
    assert [r["user_id"] for r in rows[:2]] == [str(rich.id), str(poor.id)]
    assert rows[0]["available"] == "900.00"
    assert len(f.get("/api/v1/wallet/accounts?min_balance=100").json()["results"]) == 1
    assert client_for("support").get("/api/v1/wallet/accounts").status_code == 403
    assert api(rich).get("/api/v1/wallet/accounts").status_code == 403
    eid = LedgerEntry.objects.get(idempotency_key="a1").pk
    mine = api(rich).get(f"/api/v1/wallet/entries/{eid}")
    assert mine.status_code == 200 and mine.json()["user_id"] == str(rich.id)
    assert api(poor).get(f"/api/v1/wallet/entries/{eid}").status_code == 404
    assert client_for("support").get(f"/api/v1/wallet/entries/{eid}").status_code == 200
    assert f.get(f"/api/v1/wallet/entries/{uuid.uuid4()}").status_code == 404


def test_decision_emails_go_to_the_customer():
    import importlib

    from apps.identity.models import User
    from apps.kernel.outbox import relay_pending
    from apps.notifications import handlers
    from apps.notifications.models import Notification

    importlib.reload(handlers)  # other tests clear the subscriber registry
    u = user()
    User.objects.filter(pk=u.pk).update(email="buyer@example.com")
    t1 = request_topup(api(u))  # a request by someone else does not matter
    mine = request_topup(api(u), reference="MINE1")
    f = client_for("finance")
    decide(f, mine["id"], "approve")
    decide(f, t1["id"], "reject", {"reason": "no deposit found"})
    relay_pending()
    got = {
        n.template: n.body_text for n in Notification.objects.filter(to_email="buyer@example.com")
    }
    assert (
        "approved" in got["topup_approved"].lower() and "no deposit found" in got["topup_rejected"]
    )
