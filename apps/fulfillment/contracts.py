"""Public surface of fulfillment for later slices (accounting reads COD cash, notifications read
tracking). Beyond these lookups consume the `shipment.*` outbox events."""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from apps.fulfillment.models import Shipment


@dataclass(frozen=True)
class ShipmentInfo:
    shipment_id: uuid.UUID
    order_id: uuid.UUID
    courier: str
    status: str
    tracking_code: str
    cod_amount: Decimal
    cod_collected: Decimal
    cod_remitted: Decimal


def shipment_for_order(order_id: uuid.UUID) -> ShipmentInfo | None:
    row = (
        Shipment.objects.filter(order_id=order_id)
        .exclude(status__in=["cancelled", "failed"])
        .first()
    )
    if row is None:
        return None
    return ShipmentInfo(
        row.pk,
        row.order_id,
        row.courier,
        row.status,
        row.tracking_code,
        row.cod_amount,
        row.cod_collected,
        row.cod_remitted,
    )


def cod_outstanding() -> dict:
    """Cash collected by couriers but not yet remitted, and COD still to be collected."""
    from django.db.models import Count, Sum

    from apps.fulfillment.models import Shipment

    live = Shipment.objects.exclude(status__in=["cancelled", "failed"]).filter(cod_amount__gt=0)
    agg = live.aggregate(
        n=Count("id"),
        amount=Sum("cod_amount"),
        collected=Sum("cod_collected"),
        remitted=Sum("cod_remitted"),
    )
    zero = Decimal("0.00")
    amount, collected, remitted = (agg[k] or zero for k in ("amount", "collected", "remitted"))
    return {
        "shipments": agg["n"],
        "cod_total": amount,
        "collected": collected,
        "remitted": remitted,
        "awaiting_remittance": collected - remitted,
        "awaiting_collection": amount - collected,
    }
