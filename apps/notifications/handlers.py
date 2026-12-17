"""Event -> email. Recipient: the order's email, else the user's account email. The dedupe key is
`<event id>:<template>`, so a redelivered event never sends twice."""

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
