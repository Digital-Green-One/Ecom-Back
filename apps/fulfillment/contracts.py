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
