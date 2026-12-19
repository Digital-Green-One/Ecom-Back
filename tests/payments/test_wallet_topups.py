"""Online wallet top-ups: the wallet is credited once, only by a verified gateway outcome."""

import uuid
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.kernel.outbox import OutboxEvent
from apps.payments import gateways, services
from apps.payments.gateways.http import HttpError
from apps.payments.gateways.stripe import StripeGateway
from apps.payments.models import Payment, PaymentAttempt
from apps.wallet import contracts as wallet
from tests.catalog.conftest import client_for
from tests.payments.test_payments import (  # noqa: F401
    API,
    FakeHttp,
    _gateways,
    customer,
    hook,
    pay,
    stripe_event,
)

pytestmark = pytest.mark.django_db
URL = f"{API}/payments/wallet-topups"


def topup(c, amount="300.00", gateway="stripe", key=None):
    gateways.override("stripe", StripeGateway(FakeHttp({"id": "cs_t", "url": "https://pay/topup"})))
    return c.post(
        URL,
        {"gateway": gateway, "amount": amount},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key or f"tu-{uuid.uuid4().hex}",
    )


def test_initiate_creates_a_topup_payment_not_an_order_payment():
    u, c = customer()
    r = topup(c)
    assert r.status_code == 201, r.content
    att = r.json()
    assert att["redirect_url"] == "https://pay/topup" and att["amount"] == "300.00"
    p = Payment.objects.get()
    assert (p.purpose, p.order_id, p.user_id) == ("wallet_topup", None, u.id)
    assert p.order_number.startswith("TU")
    assert wallet.balance(u.id).balance == Decimal("0.00")  # nothing credited yet


def test_initiate_is_idempotent_validated_and_customer_only():
    _, c = customer()
    r1 = topup(c, key="same-key")
    r2 = topup(c, key="same-key")
    assert r1.json()["id"] == r2.json()["id"] and Payment.objects.count() == 1
    assert topup(c, amount="1.00").json()["code"] == "TOPUP_AMOUNT_OUT_OF_RANGE"
    assert c.post(URL, {"gateway": "stripe", "amount": "50"}, format="json").status_code == 400
    assert topup(client_for("finance")).status_code == 403
    assert topup(client_for(None)).status_code == 401


def test_verified_webhook_credits_once_and_replays_are_noops():
    u, c = customer()
    att = topup(c).json()
    body, headers = stripe_event(att["reference"], "300.00", eid="evt_fixed")
    assert hook(body, headers).json()["status"] == "applied"
    assert wallet.balance(u.id).balance == Decimal("300.00")
    assert hook(body, headers).json()["status"] == "duplicate"
    assert pay(att).json()["status"] == "noop"  # a new event for the same attempt
    assert wallet.balance(u.id).balance == Decimal("300.00")
    assert Payment.objects.get().status == "succeeded"
    types = list(OutboxEvent.objects.values_list("type", flat=True))
    assert "payment.succeeded" not in types  # would double-book cash in accounting
    assert "payment.topup_succeeded" in types and types.count("wallet.credited") == 1


def test_amount_mismatch_flags_and_credits_nothing():
    u, c = customer()
    att = topup(c, "300.00").json()
    pay(att, amount="30.00")
    assert wallet.balance(u.id).balance == Decimal("0.00")
    assert Payment.objects.get().status == "flagged"


def test_failure_and_expiry_never_touch_orders():
    u, c = customer()
    att = topup(c).json()
    with mock.patch("apps.payments.services.ordering") as ordering:
        pay(att, status="unpaid", kind="checkout.session.expired")
        late = topup(c).json()
        PaymentAttempt.objects.filter(reference=late["reference"]).update(
            created_at=timezone.now() - timedelta(days=2)
        )
        assert services.expire_stale() >= 1
        assert not ordering.cancel_unpaid.called and not ordering.confirm_paid.called
    assert wallet.balance(u.id).balance == Decimal("0.00")
    assert set(Payment.objects.values_list("status", flat=True)) == {"expired"}


def test_topup_payment_cannot_be_refunded_through_payments():
    u, c = customer()
    att = topup(c).json()
    pay(att)
    pid = Payment.objects.get().pk
    r = client_for("finance").post(
        f"{API}/payments/{pid}/refunds",
        {"method": "wallet", "reason": "x"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="rf-1",
    )
    assert (r.status_code, r.json()["code"]) == (409, "PAYMENT_NOT_REFUNDABLE")
    assert wallet.balance(u.id).balance == Decimal("300.00")


def test_gateway_failure_leaves_no_payment_behind():
    _, c = customer()
    gateways.override("stripe", StripeGateway(FakeHttp(HttpError("down"))))
    r = c.post(URL, {"gateway": "stripe", "amount": "50"}, format="json", HTTP_IDEMPOTENCY_KEY="k1")
    assert r.status_code == 502
    assert not Payment.objects.exists()  # the whole idempotent unit rolled back


def test_return_redirects_to_the_topup_page(settings):
    settings.PAYMENTS_TOPUP_RETURN_URL = "https://shop.test/account/wallet"
    r = APIClient().get(f"{API}/payments/return/stripe?outcome=success&purpose=wallet_topup")
    assert r.status_code == 302 and r["Location"].startswith("https://shop.test/account/wallet?")
