"""Event -> email. Recipient: the order's email, else the user's account email. The dedupe key is
`<event id>:<template>`, so a redelivered event never sends twice."""

from django.conf import settings

from apps.identity import contracts as identity
from apps.kernel.events import EventEnvelope, subscribe
from apps.notifications import services
from apps.ordering import contracts as ordering

CONSUMER = "notifications"


def _notify(event: EventEnvelope, template: str, **extra) -> None:
    p = event.payload
    info = ordering.get_order_info(p["order_id"])
    user_id = p.get("user_id") or (info.user_id if info else None)
    email = (info.email if info else "") or (identity.get_email(user_id) if user_id else None)
    ctx = {
        "number": (info.number if info else p.get("number", "")),
        "currency": (info.currency if info else p.get("currency", "BDT")),
        "total": (info.grand_total if info else p.get("grand_total", "")),
        **extra,
    }
    services.enqueue(email, template, ctx, f"{event.id}:{template}", user_id)


@subscribe("order.placed", 1, CONSUMER)
def order_placed(event: EventEnvelope) -> None:
    _notify(event, "order_placed")


@subscribe("order.shipped", 1, CONSUMER)
def order_shipped(event: EventEnvelope) -> None:
    _notify(event, "order_shipped")


@subscribe("order.delivered", 1, CONSUMER)
def order_delivered(event: EventEnvelope) -> None:
    _notify(event, "order_delivered")


@subscribe("order.cancelled", 1, CONSUMER)
def order_cancelled(event: EventEnvelope) -> None:
    _notify(event, "order_cancelled")


@subscribe("payment.succeeded", 1, CONSUMER)
def payment_received(event: EventEnvelope) -> None:
    _notify(event, "payment_received", amount=event.payload["amount"])


def _storefront(path: str, token: str = "") -> str:
    url = f"{settings.STOREFRONT_BASE_URL}{path}"
    return f"{url}?token={token}" if token else url


def _account_mail(event: EventEnvelope, template: str, link: str) -> None:
    p = event.payload
    user_id = p.get("user_id")
    email = p.get("email") or (identity.get_email(user_id) if user_id else None)
    services.enqueue(email, template, {"link": link}, f"{event.id}:{template}", user_id)


@subscribe("identity.email_verification_requested", 1, CONSUMER)
def email_verification_requested(event: EventEnvelope) -> None:
    _account_mail(event, "email_verify", _storefront("/verify-email", event.payload["token"]))


@subscribe("identity.password_reset_requested", 1, CONSUMER)
def password_reset_requested(event: EventEnvelope) -> None:
    _account_mail(event, "password_reset", _storefront("/reset-password", event.payload["token"]))


@subscribe("identity.password_changed", 1, CONSUMER)
def password_changed(event: EventEnvelope) -> None:
    _account_mail(event, "password_changed", _storefront("/forgot-password"))

