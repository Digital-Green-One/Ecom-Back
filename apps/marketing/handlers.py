"""Order -> server-side Purchase. When a purchase counts:
- cash on delivery (any non-online method): at `order.placed`;
- online payment: at `order.confirmed`, which only happens once the payment is captured.
Both may arrive for one order; `SentEvent` (and the inbox) make sure a provider sees it once.
The browser pixel must use the same event id (`order-<order_id>`) so the platform dedupes."""

import uuid

from apps.kernel.events import EventEnvelope, subscribe
from apps.marketing import services
from apps.marketing.providers import PurchaseLine
from apps.ordering import contracts as ordering

CONSUMER = "marketing"


def _purchase(order_id: uuid.UUID, online: bool) -> None:
    order = ordering.get_tracking_order(order_id)
    if order is None or (order.payment_method == "online") != online:
        return
    if online and order.payment_status != "paid":
        return
    base = {
        "order_id": str(order.order_id),
        "number": order.number,
        "value": str(order.grand_total),
        "currency": order.currency,
        "email": order.email,
        "phone": order.phone,
    }
    lines = [
        PurchaseLine(str(x.product_id), str(x.variant_id), x.qty, str(x.unit_price))
        for x in order.lines
    ]
    services.send_purchase(f"order-{order.order_id}", base, lines)


@subscribe("order.placed", 1, CONSUMER)
def order_placed(event: EventEnvelope) -> None:
    _purchase(uuid.UUID(str(event.payload["order_id"])), online=False)


@subscribe("order.confirmed", 1, CONSUMER)
def order_confirmed(event: EventEnvelope) -> None:
    _purchase(uuid.UUID(str(event.payload["order_id"])), online=True)
