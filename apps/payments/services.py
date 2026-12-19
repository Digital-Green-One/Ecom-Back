"""Payments writes. Money moves only through verified gateway outcomes: a webhook/IPN is
authenticated by its adapter, deduplicated by (gateway, event id), matched to an attempt by our
reference, checked against the attempt's amount/currency, and only then confirms the order. Any
mismatch flags the attempt for review and never confirms.
"""

import uuid
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.identity import contracts as identity
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import publish_event
from apps.ordering import contracts as ordering
from apps.payments import selectors
from apps.payments.gateways import NAMES, get_gateway
from apps.payments.gateways.base import Outcome, RefundRequest, SessionRequest
from apps.payments.models import (
    AttemptStatus,
    GatewayEvent,
    Payment,
    PaymentAttempt,
    PaymentEvent,
    PaymentStatus,
    Purpose,
    Refund,
)
from apps.wallet import contracts as wallet

FAILURES = ("failed", "cancelled", "expired")


def _event(payment: Payment, to: str, attempt=None, note: str = "", actor_id=None) -> None:
    PaymentEvent.objects.create(
        payment=payment,
        attempt_id=attempt.pk if attempt else None,
        from_status=payment.status,
        to_status=to,
        note=note[:255],
        actor_id=actor_id,
    )


def _set_status(payment: Payment, to: str, attempt=None, note: str = "") -> None:
    _event(payment, to, attempt, note)
    payment.status = to
    if note:
        payment.note = note[:255]
    payment.save_with_version(payment.version)


def _publish(kind: str, payment: Payment, **extra) -> None:
    publish_event(
        f"payment.{kind}",
        1,
        "payment",
        payment.pk,
        {
            "payment_id": payment.pk,
            "order_id": payment.order_id,
            "user_id": payment.user_id,
            "amount": payment.amount,
            "currency": payment.currency,
            **extra,
        },
    )


def _urls(gateway: str, purpose: str = Purpose.ORDER) -> dict[str, str]:
    base = f"{settings.PAYMENTS_PUBLIC_BASE_URL}/api/v1/payments"
    ret = f"{base}/return/{gateway}"
    extra = "" if purpose == Purpose.ORDER else f"&purpose={purpose}"
    return {
        "success_url": f"{ret}?outcome=success{extra}",
        "fail_url": f"{ret}?outcome=fail{extra}",
        "cancel_url": f"{ret}?outcome=cancel{extra}",
        "ipn_url": f"{base}/webhooks/{gateway}",
    }


def initiate(
    actor: Actor | None, order_id: uuid.UUID, gateway: str, phone: str = ""
) -> PaymentAttempt:
    """Start a gateway session for an online, still-pending order. Owner only (guest orders:
    matched by the order's phone). Returns the attempt with its redirect URL."""
    if gateway not in NAMES:
        raise ApiError("GATEWAY_UNSUPPORTED", 400, "Unknown payment gateway.")
    info = ordering.get_order_info(order_id)
    owns = info is not None and (
        (actor is not None and info.user_id == actor.user_id)
        if info.user_id
        else bool(phone) and phone == info.phone
    )
    if not owns:
        raise ApiError("ORDER_NOT_FOUND", 404, "Order not found.")
    if info.payment_method != "online":
        raise ApiError("ORDER_NOT_ONLINE", 409, "This order is not an online-payment order.")
    if info.status != "pending" or info.payment_status != "unpaid":
        raise ApiError("ORDER_NOT_PAYABLE", 409, "This order can no longer be paid.")
    due = Money.of(info.grand_total - info.wallet_amount, info.currency)
    if due.amount <= 0:
        raise ApiError("NOTHING_TO_PAY", 409, "Nothing is left to pay online.")
    gw = get_gateway(gateway)
    with transaction.atomic():
        Payment.objects.get_or_create(
            order_id=order_id,
            defaults={
                "order_number": info.number,
                "user_id": info.user_id,
                "amount": due.amount,
                "currency": due.currency,
            },
        )
        payment = Payment.objects.select_for_update().get(order_id=order_id)
        if payment.status == PaymentStatus.SUCCEEDED:
            raise ApiError("ALREADY_PAID", 409, "This order is already paid.")
        attempt = PaymentAttempt.objects.create(
            payment=payment,
            gateway=gateway,
            reference=f"PAY{uuid.uuid4().hex[:28]}",
            amount=payment.amount,
            currency=payment.currency,
        )
    return _open_session(gw, gateway, payment, attempt, info.number, info.customer_name,
                         info.email, info.phone, info.address)  # fmt: skip


def _open_session(gw, gateway, payment, attempt, number, name, email, phone, address):
    try:  # the gateway call stays outside any transaction
        session = gw.create_session(
            SessionRequest(
                reference=attempt.reference,
                amount=payment.amount,
                currency=payment.currency,
                order_number=number,
                customer_name=name,
                email=email,
                phone=phone,
                address=address,
                description="Wallet top-up" if payment.purpose == Purpose.WALLET_TOPUP else "",
                **_urls(gateway, payment.purpose),
            )
        )
    except ApiError as exc:
        PaymentAttempt.objects.filter(pk=attempt.pk).update(status="failed", note=exc.code)
        if payment.purpose == Purpose.WALLET_TOPUP:  # nothing else will ever settle this payment
            Payment.objects.filter(pk=payment.pk).update(status=PaymentStatus.FAILED, note=exc.code)
        raise
    attempt.gateway_ref, attempt.redirect_url = session.gateway_ref, session.redirect_url
    attempt.save(update_fields=["gateway_ref", "redirect_url", "updated_at"])
    Payment.objects.filter(pk=payment.pk).update(gateway=gateway)
    return attempt


def initiate_topup(actor: Actor, gateway: str, amount: Money) -> PaymentAttempt:
    """Start an online wallet top-up. The wallet is credited only when the verified gateway
    outcome arrives (once: the credit key is the payment id), never from the browser return."""
    if gateway not in NAMES:
        raise ApiError("GATEWAY_UNSUPPORTED", 400, "Unknown payment gateway.")
    if amount.amount <= 0:
        raise ApiError("INVALID_AMOUNT", 400, "Amount must be greater than zero.")
    wallet.check_topup_amount(amount.amount)
    gw = get_gateway(gateway)
    with transaction.atomic():
        payment = Payment.objects.create(
            purpose=Purpose.WALLET_TOPUP,
            user_id=actor.user_id,
            order_number="TU" + uuid.uuid4().hex[:10].upper(),
            amount=amount.amount,
            currency=amount.currency,
        )
        attempt = PaymentAttempt.objects.create(
            payment=payment,
            gateway=gateway,
            reference=f"PAY{uuid.uuid4().hex[:28]}",
            amount=payment.amount,
            currency=payment.currency,
        )
    return _open_session(
        gw, gateway, payment, attempt, "Wallet top-up", "Customer",
        identity.get_email(actor.user_id) or "", "01000000000", "N/A",
    )  # fmt: skip


def handle_outcome(gateway: str, outcome: Outcome) -> str:
    """Apply a verified gateway statement. Returns applied|duplicate|noop|flagged|unknown."""
    with transaction.atomic():
        try:
            with transaction.atomic():
                GatewayEvent.objects.create(
                    gateway=gateway, event_id=outcome.event_id, kind=outcome.kind
                )
        except IntegrityError:
            return "duplicate"
        attempt = PaymentAttempt.objects.filter(
            reference=outcome.reference, gateway=gateway
        ).first()
        if attempt is None:
            result = "unknown"
        else:
            payment = Payment.objects.select_for_update().get(pk=attempt.payment_id)
            attempt = PaymentAttempt.objects.get(pk=attempt.pk)
            if outcome.status == "succeeded":
                result = _succeed(payment, attempt, outcome)
            elif outcome.status in FAILURES:
                result = _fail(payment, attempt, outcome.status)
            else:
                result = "noop"
        GatewayEvent.objects.filter(gateway=gateway, event_id=outcome.event_id).update(
            result=result
        )
    return result


def _flag(payment: Payment, attempt: PaymentAttempt, note: str) -> str:
    attempt.status, attempt.note = AttemptStatus.FLAGGED, note[:255]
    attempt.save(update_fields=["status", "note", "updated_at"])
    if payment.status != PaymentStatus.SUCCEEDED:
        _set_status(payment, PaymentStatus.FLAGGED, attempt, note)
    else:
        _event(payment, payment.status, attempt, note)
    audit.record(
        "payments.payment.flagged",
        "payment",
        str(payment.pk),
        after={"note": note, "attempt": attempt.reference},
    )
    _publish("flagged", payment, note=note)
    return "flagged"


def _succeed(payment: Payment, attempt: PaymentAttempt, outcome: Outcome) -> str:
    if attempt.status == AttemptStatus.SUCCEEDED:
        return "noop"
    if outcome.amount != attempt.amount or outcome.currency != attempt.currency:
        return _flag(
            payment, attempt, f"amount/currency mismatch: got {outcome.amount} {outcome.currency}"
        )
    if payment.status == PaymentStatus.SUCCEEDED:
        return _flag(payment, attempt, "duplicate capture; refund required")
    attempt.status, attempt.gateway_txn_id = AttemptStatus.SUCCEEDED, outcome.txn_id
    attempt.save(update_fields=["status", "gateway_txn_id", "updated_at"])
    payment.captured_at = timezone.now()
    payment.gateway = attempt.gateway
    _set_status(payment, PaymentStatus.SUCCEEDED, attempt, "captured")
    if payment.purpose == Purpose.WALLET_TOPUP:
        return _credit_topup(payment, attempt)
    order_status = ordering.confirm_paid(payment.order_id)
    if order_status in ("cancelled", "returned"):
        payment.note = "order was cancelled before payment arrived; refund required"
        payment.save_with_version(payment.version)
        _publish("orphaned", payment)
    audit.record(
        "payments.payment.succeeded", "payment", str(payment.pk), after={"gateway": attempt.gateway}
    )
    _publish("succeeded", payment, gateway=attempt.gateway)
    return "applied"


def _credit_topup(payment: Payment, attempt: PaymentAttempt) -> str:
    """Wallet ledger credit (idempotent on the payment id). Accounting books the cash from the
    wallet's own `wallet.credited` event, so this deliberately emits no `payment.succeeded`."""
    wallet.credit(
        payment.user_id,
        Money.of(payment.amount, payment.currency),
        "topup",
        f"payment:{payment.pk}",
        f"payment-topup:{payment.pk}",
    )
    audit.record(
        "payments.topup.succeeded",
        "payment",
        str(payment.pk),
        after={"gateway": attempt.gateway, "amount": payment.amount},
    )
    _publish("topup_succeeded", payment, gateway=attempt.gateway)
    return "applied"


def _fail(payment: Payment, attempt: PaymentAttempt, status: str) -> str:
    if attempt.status != AttemptStatus.PENDING:
        return "noop"
    attempt.status = status
    attempt.save(update_fields=["status", "updated_at"])
    if payment.status == PaymentStatus.SUCCEEDED:
        return "noop"
    still_open = (
        payment.attempts.filter(status=AttemptStatus.PENDING).exclude(pk=attempt.pk).exists()
    )
    if not still_open:
        if payment.status != PaymentStatus.FLAGGED:
            _set_status(payment, status, attempt)
        if payment.purpose == Purpose.WALLET_TOPUP:
            return "applied"  # nothing was reserved, nothing to undo
        ordering.cancel_unpaid(payment.order_id, f"payment {status}")
        _publish("failed", payment, status=status)
    return "applied"


def expire_stale(now=None) -> int:
    """Expire unpaid attempts past the TTL (the order's stock/coupon/wallet hold is released)."""
    cutoff = (now or timezone.now()) - timedelta(minutes=settings.PAYMENTS_ATTEMPT_TTL_MINUTES)
    count = 0
    for pk in (
        PaymentAttempt.objects.filter(status="pending", created_at__lt=cutoff)
        .values_list("payment_id", flat=True)
        .distinct()
    ):
        with transaction.atomic():
            payment = Payment.objects.select_for_update().get(pk=pk)
            for attempt in payment.attempts.filter(status="pending", created_at__lt=cutoff):
                count += _fail(payment, attempt, "expired") == "applied"
    return count


def refund(
    actor: Actor, payment_id: uuid.UUID, amount: Money | None, method: str, reason: str, key: str
) -> Refund:
    """Full (amount None) or partial refund of a captured payment, to the gateway or the wallet."""
    if not actor.has_role(*selectors.REFUND_ROLES):
        raise ApiError("FORBIDDEN", 403, "Not allowed.")
    with transaction.atomic():
        existing = Refund.objects.filter(idempotency_key=key).first()
        if existing is not None:
            if existing.payment_id != payment_id:
                raise ApiError("IDEMPOTENCY_CONFLICT", 409, "The key was used for another refund.")
            return existing
        payment = Payment.objects.select_for_update().filter(pk=payment_id).first()
        if payment is None:
            raise ApiError("PAYMENT_NOT_FOUND", 404, "Payment not found.")
        if payment.purpose == Purpose.WALLET_TOPUP:
            raise ApiError(
                "PAYMENT_NOT_REFUNDABLE",
                409,
                "A wallet top-up is reversed with a wallet adjustment.",
            )
        if payment.status != PaymentStatus.SUCCEEDED:
            raise ApiError("PAYMENT_NOT_CAPTURED", 409, "Only a captured payment can be refunded.")
        left = payment.amount - payment.refunded_amount
        value = left if amount is None else amount.amount
        if value <= 0 or value > left:
            raise ApiError("REFUND_EXCEEDS_PAYMENT", 409, f"At most {left} can still be refunded.")
        refund_id = uuid.uuid4()
        gateway_ref = ""
        if method == "wallet":
            if payment.user_id is None:
                raise ApiError(
                    "WALLET_REFUND_UNAVAILABLE", 409, "Guest payments cannot go to a wallet."
                )
            wallet.credit(
                payment.user_id,
                Money.of(value, payment.currency),
                "refund",
                f"payment:{payment.pk}",
                f"payment-refund:{refund_id}",
            )
        else:
            attempt = payment.attempts.filter(status=AttemptStatus.SUCCEEDED).first()
            if attempt is None:
                raise ApiError("PAYMENT_NOT_CAPTURED", 409, "No captured attempt.")
            result = get_gateway(attempt.gateway).refund(
                RefundRequest(
                    attempt.reference, attempt.gateway_txn_id, value, payment.currency, reason, key
                )
            )
            gateway_ref = result.refund_id
        row = Refund.objects.create(
            id=refund_id,
            payment=payment,
            amount=value,
            method=method,
            reference=gateway_ref,
            reason=reason,
            actor_id=actor.user_id,
            idempotency_key=key,
        )
        payment.refunded_amount += value
        payment.save_with_version(payment.version)
        _event(payment, payment.status, note=f"refund {value} via {method}", actor_id=actor.user_id)
        audit.record(
            "payments.payment.refunded",
            "payment",
            str(payment.pk),
            after={"amount": value, "method": method, "reason": reason},
        )
        _publish("refunded", payment, refund_amount=value, method=method)
    return row
