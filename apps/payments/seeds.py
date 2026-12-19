"""Demo payments for local development (dev only). Real gateways are never called: while the
seeder runs, a fake adapter answers for both gateways (fake session and refund references),
and the "gateway statements" are fed through the same `handle_outcome` the webhooks use, so
attempts, payments, events, order confirmation, refunds and accounting events all happen for
real. Called by the order seeder (an order is paid or fails as part of its story)."""

import itertools
import uuid
from contextlib import contextmanager
from decimal import Decimal

from apps.identity import contracts as identity
from apps.kernel.money import Money
from apps.payments import services
from apps.payments.gateways import NAMES, override
from apps.payments.gateways.base import Outcome, RefundResult, Session
from apps.payments.models import Payment

_counter = itertools.count(1)


class DemoGateway:
    """Stands in for SSLCommerz / Stripe: nothing leaves the process."""

    def __init__(self, name: str) -> None:
        self.name = name

    def create_session(self, request):
        n = next(_counter)
        return Session(
            gateway_ref=f"demo-{self.name}-sess-{request.reference[-8:]}-{n}",
            redirect_url=f"https://sandbox.example.test/{self.name}/pay/{request.reference}",
        )

    def parse_webhook(self, headers, body):  # never used: outcomes are injected directly
        return None

    def refund(self, request):
        return RefundResult(refund_id=f"demo-refund-{request.reference[-8:]}-{next(_counter)}")


@contextmanager
def demo_gateways():
    for name in NAMES:
        override(name, DemoGateway(name))
    try:
        yield
    finally:
        for name in NAMES:
            override(name, None)


def _actor(user_id):
    return identity.get_actor(user_id) if user_id else None


def pay_order(
    order_id: uuid.UUID,
    user_id: uuid.UUID | None,
    gateway: str,
    outcome: str,
    phone: str = "",
    txn: str = "",
) -> str:
    """Open a gateway session for the order and settle it as `succeeded`, `failed`, `cancelled`,
    `flagged` (amount mismatch: money never confirms the order) or `pending` (abandoned at the
    gateway). Returns the payment status."""
    attempt = services.initiate(_actor(user_id), order_id, gateway, phone)
    if outcome != "pending":
        amount = attempt.amount - Decimal("10") if outcome == "flagged" else attempt.amount
        status = "succeeded" if outcome == "flagged" else outcome
        services.handle_outcome(
            gateway,
            Outcome(
                event_id=f"demo-evt-{attempt.reference}",
                kind="demo",
                reference=attempt.reference,
                status=status,
                amount=amount,
                currency=attempt.currency,
                txn_id=txn or f"DEMO-TXN-{attempt.reference[-8:].upper()}",
            ),
        )
    return Payment.objects.get(order_id=order_id).status


def topup_online(user_id: uuid.UUID, gateway: str, amount: str, outcome: str) -> str:
    """An online wallet top-up that succeeds (credits the wallet) or fails."""
    attempt = services.initiate_topup(identity.get_actor(user_id), gateway, Money.of(amount))
    services.handle_outcome(
        gateway,
        Outcome(
            event_id=f"demo-evt-{attempt.reference}",
            kind="demo",
            reference=attempt.reference,
            status=outcome,
            amount=attempt.amount,
            currency=attempt.currency,
            txn_id=f"DEMO-TXN-{attempt.reference[-8:].upper()}",
        ),
    )
    return Payment.objects.get(attempts__pk=attempt.pk).status


def refund_order(
    staff_id: uuid.UUID,
    order_id: uuid.UUID,
    method: str,
    amount: str | None,
    reason: str,
    key: str,
) -> None:
    payment = Payment.objects.get(order_id=order_id)
    if payment.refunds.filter(idempotency_key=key).exists():
        return
    services.refund(
        identity.get_actor(staff_id),
        payment.pk,
        Money.of(amount) if amount else None,
        method,
        reason,
        key,
    )
