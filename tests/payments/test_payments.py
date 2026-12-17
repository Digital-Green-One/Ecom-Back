import hashlib
import hmac
import itertools
import json
import time
import uuid
from decimal import Decimal

import pytest
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.identity import services as identity_services
from apps.inventory.models import StockLevel
from apps.kernel.errors import ApiError
from apps.ordering.models import Order
from apps.payments import gateways, services
from apps.payments.gateways.base import RefundResult, Session
from apps.payments.gateways.http import HttpError
from apps.payments.gateways.sslcommerz import SslcommerzGateway
from apps.payments.gateways.stripe import StripeGateway
from apps.payments.models import Payment, PaymentAttempt, PaymentEvent
from apps.wallet import contracts as wallet
from tests.ordering.conftest import place, staff

pytestmark = pytest.mark.django_db
API = "/api/v1"
_n = itertools.count(1)
SECRET = "whsec_test"


class FakeHttp:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def _next(self, *call):
        self.calls.append(call)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def post_form(self, url, data, headers):
        return self._next(url, data, headers)

    def get_json(self, url, params, headers):
        return self._next(url, params, headers)


@pytest.fixture(autouse=True)
def _gateways(settings):
    settings.STRIPE_SECRET_KEY, settings.STRIPE_WEBHOOK_SECRET = "sk_test", SECRET
    settings.SSLCOMMERZ_STORE_ID, settings.SSLCOMMERZ_STORE_PASSWORD = "store", "pw"
    yield
    for name in gateways.NAMES:
        gateways.override(name, None)


def customer():
    u = identity_services.register_customer(f"0191{next(_n):07d}", "correct-horse-battery")
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(u)}")
    return u, c


def online_order(variants, qty=1, body=None):
    u, c = customer()
    order = place(c, variants[0], qty, {"payment_method": "online", **(body or {})})
    return u, c, order


def start(c, order, gateway="stripe", http=None):
    """Initiate via the API with a fake-HTTP real adapter; returns the attempt JSON."""
    cls = StripeGateway if gateway == "stripe" else SslcommerzGateway
    sess = (
        {"id": "cs_1", "url": "https://pay/x"}
        if gateway == "stripe"
        else {"status": "SUCCESS", "GatewayPageURL": "https://pay/x", "sessionkey": "sk"}
    )
    gateways.override(gateway, cls(http or FakeHttp(sess)))
    r = c.post(f"{API}/orders/{order['id']}/payments", {"gateway": gateway}, format="json")
    assert r.status_code == 201, r.content
    return r.json()


def stripe_event(ref, amount, status="paid", kind="checkout.session.completed", eid=None, ts=None):
    body = json.dumps(
        {
            "id": eid or f"evt_{next(_n)}",
            "type": kind,
            "data": {
                "object": {
                    "client_reference_id": ref,
                    "amount_total": int(Decimal(amount) * 100),
                    "currency": "bdt",
                    "payment_status": status,
                    "payment_intent": "pi_1",
                }
            },
        }
    ).encode()
    ts = str(ts or int(time.time()))
    sig = hmac.new(SECRET.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return body, {"HTTP_STRIPE_SIGNATURE": f"t={ts},v1={sig}"}


def hook(body, headers, gateway="stripe"):
    return APIClient().post(
        f"{API}/payments/webhooks/{gateway}", body, content_type="application/json", **headers
    )


def pay(attempt, amount=None, **kw):
    return hook(*stripe_event(attempt["reference"], amount or attempt["amount"], **kw))


def order_row(order):
    return Order.objects.get(pk=order["id"])


def test_online_checkout_stays_pending_and_cannot_be_confirmed_by_staff(variants):
    _, _, order = online_order(variants)
    assert (order["status"], order["payment_method"]) == ("pending", "online")
    r = staff().post(
        f"{API}/orders/{order['id']}/transition",
        {"to": "confirmed"},
        format="json",
        HTTP_IF_MATCH=f'"{order_row(order).version}"',
    )
    assert order_row(order).status == "pending", r.content


def test_initiate_requires_configuration_ownership_and_online_order(variants, settings):
    _, c, order = online_order(variants)
    settings.STRIPE_SECRET_KEY = ""  # blank credentials -> 503, nothing leaves the process
    r = c.post(f"{API}/orders/{order['id']}/payments", {"gateway": "stripe"}, format="json")
    assert (r.status_code, r.json()["code"]) == (503, "GATEWAY_NOT_CONFIGURED")
    _, other = customer()
    gateways.override("stripe", StripeGateway(FakeHttp()))
    r = other.post(f"{API}/orders/{order['id']}/payments", {"gateway": "stripe"}, format="json")
    assert r.status_code == 404
    cod = place(c, variants[1], 1)
    r = c.post(f"{API}/orders/{cod['id']}/payments", {"gateway": "stripe"}, format="json")
    assert r.json()["code"] == "ORDER_NOT_ONLINE"


def test_initiate_builds_stripe_session_in_minor_units(variants):
    _, c, order = online_order(variants)
    http = FakeHttp({"id": "cs_1", "url": "https://pay/x"})
    a = start(c, order, http=http)
    url, data, headers = http.calls[0]
    assert url.endswith("/v1/checkout/sessions") and headers["Authorization"] == "Bearer sk_test"
    assert data["line_items[0][price_data][unit_amount]"] == "20000"  # 100 price + 100 delivery
    assert data["client_reference_id"] == a["reference"] and a["redirect_url"] == "https://pay/x"


def test_stripe_webhook_confirms_order_and_replay_is_noop(variants):
    _, c, order = online_order(variants)
    a = start(c, order)
    body, headers = stripe_event(a["reference"], a["amount"])
    assert hook(body, headers).json() == {"status": "applied"}
    row = order_row(order)
    assert (row.status, row.payment_status) == ("confirmed", "paid")
    assert hook(body, headers).json() == {"status": "duplicate"}
    assert pay(a).json() == {"status": "noop"}  # same capture, new event id
    p = Payment.objects.get(order_id=order["id"])
    assert (p.status, p.captured_at is not None) == ("succeeded", True)
    assert [e.to_status for e in p.events.all()] == ["succeeded"]
    assert c.get(f"{API}/payments/{p.pk}").json()["attempts"][0]["status"] == "succeeded"


def test_stripe_signature_tolerance_and_config(variants, settings):
    body, headers = stripe_event("x", "1")
    assert hook(body, {"HTTP_STRIPE_SIGNATURE": "t=1,v1=bad"}).status_code == 401
    assert hook(body, {}).status_code == 401
    stale = stripe_event("x", "1", ts=int(time.time()) - 3600)
    assert hook(*stale).status_code == 401
    assert hook(body, headers).json() == {"status": "unknown"}  # authentic, no such attempt
    settings.STRIPE_WEBHOOK_SECRET = ""
    assert hook(body, headers).status_code == 503


def test_amount_mismatch_is_flagged_and_never_confirms(variants):
    _, c, order = online_order(variants)
    a = start(c, order)
    assert pay(a, "1.00").json() == {"status": "flagged"}
    row = order_row(order)
    assert (row.status, row.payment_status) == ("pending", "unpaid")
    p = Payment.objects.get(order_id=order["id"])
    assert p.status == "flagged" and p.attempts.get().status == "flagged"


def test_failure_and_expiry_release_the_order(variants):
    _, c, order = online_order(variants, qty=2)
    assert StockLevel.objects.get(variant_id=variants[0]).reserved == 2
    a = start(c, order)
    assert pay(a, status="unpaid", kind="checkout.session.expired").json() == {"status": "applied"}
    assert order_row(order).status == "cancelled"
    assert StockLevel.objects.get(variant_id=variants[0]).reserved == 0
    _, c2, order2 = online_order(variants)
    start(c2, order2)
    PaymentAttempt.objects.update(created_at=timezone.now() - timezone.timedelta(hours=2))
    assert services.expire_stale() == 1
    assert order_row(order2).status == "cancelled"
    assert Payment.objects.get(order_id=order2["id"]).status == "expired"


def test_db_allows_one_success_per_payment_and_second_capture_is_flagged(variants):
    _, c, order = online_order(variants)
    a1 = start(c, order)
    a2 = start(c, order)
    assert pay(a1).json()["status"] == "applied"
    assert pay(a2).json() == {"status": "flagged"}  # duplicate capture: refund, never re-confirm
    p = Payment.objects.get(order_id=order["id"])
    assert p.status == "succeeded"
    other = p.attempts.exclude(status="succeeded").get()
    with pytest.raises(IntegrityError), transaction.atomic():
        PaymentAttempt.objects.filter(pk=other.pk).update(status="succeeded")
    with pytest.raises(IntegrityError), transaction.atomic():
        Payment.objects.create(order_id=order["id"], order_number="x", amount=1)


def test_payment_events_are_append_only(variants):
    _, c, order = online_order(variants)
    pay(start(c, order))
    with pytest.raises(DatabaseError), transaction.atomic():
        PaymentEvent.objects.all().delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        PaymentEvent.objects.all().update(note="x")


def ssl_http(tran_id, amount="200.00", status="VALID", currency="BDT"):
    return FakeHttp(
        {
            "status": status,
            "tran_id": tran_id,
            "amount": amount,
            "currency_type": currency,
            "bank_tran_id": "BT1",
        }
    )


def ipn(client, tran_id, val_id="v1", status="VALID", path="webhooks"):
    return client.post(
        f"{API}/payments/{path}/sslcommerz",
        f"tran_id={tran_id}&val_id={val_id}&status={status}&amount=999",
        content_type="application/x-www-form-urlencoded",
    )


def test_sslcommerz_ipn_revalidates_and_confirms(variants):
    _, c, order = online_order(variants)
    a = start(c, order, "sslcommerz")
    http = ssl_http(a["reference"])
    gateways.override("sslcommerz", SslcommerzGateway(http))
    anon = APIClient()
    assert ipn(anon, a["reference"]).json() == {"status": "applied"}  # forged amount=999 ignored
    assert http.calls[0][1]["val_id"] == "v1"
    assert order_row(order).payment_status == "paid"
    http.responses.append({})
    assert ipn(anon, a["reference"]).json() == {"status": "duplicate"}


@pytest.mark.parametrize(
    "tamper", [{"amount": "5.00"}, {"currency": "USD"}, {"tran_id": "someone-else"}]
)
def test_sslcommerz_mismatch_never_confirms(variants, tamper):
    _, c, order = online_order(variants)
    a = start(c, order, "sslcommerz")
    kw = {"tran_id": a["reference"], **tamper}
    gateways.override("sslcommerz", SslcommerzGateway(ssl_http(**kw)))
    r = ipn(APIClient(), a["reference"])
    assert r.json()["status"] in ("flagged", "unknown")
    assert order_row(order).status == "pending"


def test_sslcommerz_invalid_validation_and_return_redirect(variants, settings):
    _, c, order = online_order(variants)
    a = start(c, order, "sslcommerz")
    http = ssl_http(a["reference"], status="INVALID")
    http.responses.append({"status": "INVALID"})
    gateways.override("sslcommerz", SslcommerzGateway(http))
    assert ipn(APIClient(), a["reference"]).json()["status"] == "applied"
    assert order_row(order).status == "cancelled"
    settings.PAYMENTS_RETURN_URL = "https://shop.example/pay/done"
    r = ipn(APIClient(), a["reference"], val_id="v2", path="return")
    assert r.status_code == 302 and r["Location"].startswith("https://shop.example/pay/done")


def test_sslcommerz_cancel_ipn_and_adapter_errors(variants):
    _, c, order = online_order(variants)
    a = start(c, order, "sslcommerz")
    r = ipn(APIClient(), a["reference"], val_id="", status="CANCELLED")
    assert r.json() == {"status": "applied"} and order_row(order).status == "cancelled"
    from apps.payments.gateways.base import GatewayFailed, SessionRequest

    req = SessionRequest("r", Decimal("1"), "BDT", "N", "n", "", "01", "a", "s", "f", "c", "i")
    with pytest.raises(GatewayFailed):
        SslcommerzGateway(FakeHttp(HttpError(500))).create_session(req)
    with pytest.raises(GatewayFailed):
        SslcommerzGateway(FakeHttp({"status": "FAILED"})).create_session(req)


class FakeGateway:
    name = "stripe"

    def __init__(self):
        self.refunds = []

    def create_session(self, request):
        return Session("s", "https://pay")

    def parse_webhook(self, headers, body):
        return None

    def refund(self, request):
        self.refunds.append(request)
        return RefundResult("re_1")


def paid(variants):
    u, c, order = online_order(variants)
    pay(start(c, order))
    return u, c, Payment.objects.get(order_id=order["id"])


def refund(client, payment, key=None, **body):
    return client.post(
        f"{API}/payments/{payment.pk}/refunds",
        {"reason": "damaged", **body},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key or f"k{next(_n)}",
    )


def test_partial_then_full_gateway_refund_with_idempotency_and_limits(variants):
    _, _, p = paid(variants)
    fake = FakeGateway()
    gateways.override("stripe", fake)
    fin = staff("finance")
    r = refund(fin, p, "same", amount="50.00")
    assert r.status_code == 201 and r.json()["reference"] == "re_1"
    assert refund(fin, p, "same", amount="50.00").json()["id"] == r.json()["id"]
    assert len(fake.refunds) == 1 and fake.refunds[0].txn_id == "pi_1"
    assert refund(fin, p, amount="500.00").json()["code"] == "REFUND_EXCEEDS_PAYMENT"
    assert refund(fin, p).status_code == 201  # the remaining 150.00
    p.refresh_from_db()
    assert p.refunded_amount == p.amount
    assert refund(fin, p).json()["code"] == "REFUND_EXCEEDS_PAYMENT"


def test_wallet_refund_credits_wallet_once(variants):
    u, _, p = paid(variants)
    fin = staff("admin")
    r = refund(fin, p, "w1", amount="75.00", method="wallet")
    assert r.status_code == 201 and wallet.balance(u.id).balance == Decimal("75.00")
    assert refund(fin, p, "w1", amount="75.00", method="wallet").status_code == 201
    assert wallet.balance(u.id).balance == Decimal("75.00")


def test_refund_requires_role_and_captured_payment(variants):
    _, c, p = paid(variants)
    assert refund(c, p).status_code == 403
    assert refund(staff("support"), p).status_code == 403
    _, c2, order = online_order(variants)
    start(c2, order)
    unpaid = Payment.objects.get(order_id=order["id"])
    assert refund(staff("admin"), unpaid).json()["code"] == "PAYMENT_NOT_CAPTURED"
    with pytest.raises(ApiError):
        services.refund(staff_actor(), uuid.uuid4(), None, "gateway", "x", "k")


def staff_actor():
    from apps.kernel.actor import Actor

    return Actor(uuid.uuid4(), frozenset({"admin"}), frozenset())


def test_scoping_customer_sees_own_staff_sees_all(variants):
    _, c1, p1 = paid(variants)
    _, c2, p2 = paid(variants)
    ids = [x["id"] for x in c1.get(f"{API}/payments").json()["results"]]
    assert ids == [str(p1.pk)]
    assert c1.get(f"{API}/payments/{p2.pk}").status_code == 404
    both = staff("support").get(f"{API}/payments?status=succeeded").json()["results"]
    assert {x["id"] for x in both} == {str(p1.pk), str(p2.pk)}
    assert APIClient().get(f"{API}/payments").status_code == 401


def test_guest_order_initiation_needs_the_phone(variants):
    from tests.ordering.conftest import ADDRESS, checkout, fill_cart

    guest = APIClient()
    token = fill_cart(guest, variants[0])["cart_token"]
    tok = {"HTTP_X_CART_TOKEN": token}
    order = checkout(guest, body={"payment_method": "online"}, **tok).json()
    gateways.override("stripe", FakeGateway())
    url = f"{API}/orders/{order['id']}/payments"
    assert guest.post(url, {"gateway": "stripe"}, format="json").status_code == 404
    ok = guest.post(url, {"gateway": "stripe", "phone": ADDRESS["phone"]}, format="json")
    assert ok.status_code == 201
