"""Stripe Checkout. Webhooks are authenticated by the `Stripe-Signature` header
(`t=<ts>,v1=<hmac_sha256(secret, "<ts>.<body>")>`) with a timestamp tolerance against replays."""

import hashlib
import hmac
import json
import time

from django.conf import settings

from apps.payments.gateways.base import (
    GatewayAuthError,
    GatewayFailed,
    GatewayNotConfigured,
    Outcome,
    RefundRequest,
    RefundResult,
    Session,
    SessionRequest,
    to_decimal,
)
from apps.payments.gateways.http import HttpClient, HttpError

EVENTS = {
    "checkout.session.completed": None,  # decided by payment_status
    "checkout.session.async_payment_succeeded": "succeeded",
    "checkout.session.async_payment_failed": "failed",
    "checkout.session.expired": "expired",
}


def _minor(amount) -> int:
    return int((amount * 100).to_integral_value())


class StripeGateway:
    name = "stripe"

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def _headers(self, extra: dict | None = None) -> dict[str, str]:
        if not settings.STRIPE_SECRET_KEY:
            raise GatewayNotConfigured(self.name)
        return {"Authorization": f"Bearer {settings.STRIPE_SECRET_KEY}", **(extra or {})}

    def create_session(self, request: SessionRequest) -> Session:
        data = {
            "mode": "payment",
            "success_url": request.success_url,
            "cancel_url": request.cancel_url,
            "client_reference_id": request.reference,
            "metadata[reference]": request.reference,
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": request.currency.lower(),
            "line_items[0][price_data][unit_amount]": str(_minor(request.amount)),
            "line_items[0][price_data][product_data][name]": request.description
            or f"Order {request.order_number}",
        }
        if request.email:
            data["customer_email"] = request.email
        try:
            body = self.http.post_form(
                f"{settings.STRIPE_BASE_URL}/v1/checkout/sessions", data, self._headers()
            )
        except HttpError as exc:
            raise GatewayFailed(self.name, str(exc)) from None
        if not body.get("id") or not body.get("url"):
            raise GatewayFailed(self.name, "no session in response")
        return Session(body["id"], body["url"])

    def _verify(self, headers, body: bytes) -> None:
        secret = settings.STRIPE_WEBHOOK_SECRET
        if not secret:
            raise GatewayNotConfigured(self.name)
        parts = [
            p.split("=", 1) for p in (headers.get("Stripe-Signature") or "").split(",") if "=" in p
        ]
        stamp = next((v for k, v in parts if k == "t"), "")
        sigs = [v for k, v in parts if k == "v1"]
        if not stamp.isdigit() or not sigs:
            raise GatewayAuthError()
        if abs(time.time() - int(stamp)) > settings.STRIPE_WEBHOOK_TOLERANCE_SECONDS:
            raise GatewayAuthError()
        expected = hmac.new(
            secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256
        ).hexdigest()
        if not any(hmac.compare_digest(expected, s) for s in sigs):
            raise GatewayAuthError()

    def parse_webhook(self, headers, body: bytes) -> Outcome | None:
        self._verify(headers, body)
        try:
            event = json.loads(body)
            kind = event["type"]
            obj = event["data"]["object"]
        except (ValueError, KeyError, TypeError):
            return None
        if kind not in EVENTS:
            return None
        status = EVENTS[kind]
        if status is None:
            status = "succeeded" if obj.get("payment_status") == "paid" else "pending"
        amount = obj.get("amount_total")
        return Outcome(
            event_id=str(event.get("id", "")),
            kind=kind,
            reference=str(obj.get("client_reference_id") or ""),
            status=status,
            amount=to_decimal(amount) / 100
            if amount is not None and to_decimal(amount) is not None
            else None,
            currency=str(obj.get("currency") or "").upper(),
            txn_id=str(obj.get("payment_intent") or ""),
        )

    def refund(self, request: RefundRequest) -> RefundResult:
        try:
            body = self.http.post_form(
                f"{settings.STRIPE_BASE_URL}/v1/refunds",
                {"payment_intent": request.txn_id, "amount": str(_minor(request.amount))},
                self._headers({"Idempotency-Key": request.key}),
            )
        except HttpError as exc:
            raise GatewayFailed(self.name, str(exc)) from None
        if not body.get("id") or body.get("status") == "failed":
            raise GatewayFailed(self.name, "refund rejected")
        return RefundResult(body["id"], body)
