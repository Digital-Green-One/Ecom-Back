"""Shipment lifecycle: book (courier or manual), apply status updates, track COD cash.

Order effects go through `ordering.contracts.transition_order`: first movement (in_transit) ships
the order, `delivered` delivers it (shipping first if needed) and `returned` returns it. Courier
updates never raise for an order that cannot follow (a note is kept in the history instead), so a
webhook retry loop is never triggered by our own state.
"""

import logging
from decimal import Decimal

from django.db import IntegrityError, transaction

from apps.audit import contracts as audit
from apps.fulfillment.couriers import get_courier
from apps.fulfillment.couriers.base import BookingRequest, CourierUpdate
from apps.fulfillment.models import Courier, Shipment, ShipmentEvent
from apps.kernel.errors import ApiError
from apps.kernel.outbox import publish_event
from apps.ordering import contracts as ordering

logger = logging.getLogger(__name__)

MANUAL_STATUSES = ("in_transit", "on_hold", "delivered", "returned", "cancelled")
FINAL = ("returned", "cancelled")
RANK = {
    "pending": 0,
    "booked": 1,
    "in_transit": 2,
    "on_hold": 2,
    "delivered": 3,
    "returned": 4,
    "cancelled": 4,
}


def _event(shipment, status, raw, source, note="", dedupe_key=None) -> ShipmentEvent:
    return ShipmentEvent.objects.create(
        shipment=shipment,
        status=status,
        raw_status=raw,
        source=source,
        note=note[:255],
        dedupe_key=dedupe_key,
    )


def _publish(shipment: Shipment, kind: str) -> None:
    publish_event(
        f"shipment.{kind}",
        1,
        "shipment",
        shipment.pk,
        {
            "shipment_id": shipment.pk,
            "order_id": shipment.order_id,
            "courier": shipment.courier,
            "status": shipment.status,
            "cod_amount": shipment.cod_amount,
            "cod_collected": shipment.cod_collected,
        },
    )


def _store_allowed(actor, info) -> bool:
    if actor.has_role("admin", "manager"):
        return True
    return bool(set(info.store_ids) & set(actor.store_ids))


def create_shipment(actor, order_id, courier: str, *, tracking_code: str = "", note: str = ""):
    """Book a packed order with a courier (or record a manual shipment)."""
    info = ordering.get_order_info(order_id)
    if info is None or not _store_allowed(actor, info):
        raise ApiError("ORDER_NOT_FOUND", 404, "Order not found.")
    if info.status != "packed":
        raise ApiError("ORDER_NOT_PACKED", 409, "Only packed orders can be shipped.")
    cod = (
        info.grand_total - info.wallet_amount
        if info.payment_status == "unpaid"
        else Decimal("0.00")
    )
    try:
        with transaction.atomic():
            shipment = Shipment.objects.create(
                order_id=info.order_id,
                order_number=info.number,
                user_id=info.user_id,
                store_id=info.store_ids[0] if info.store_ids else None,
                courier=courier,
                status="pending",
                recipient_name=info.customer_name,
                recipient_phone=info.phone,
                recipient_address=info.address[:500],
                cod_amount=cod,
            )
            _event(shipment, "pending", "", "staff", "Shipment requested")
    except IntegrityError:
        raise ApiError(
            "SHIPMENT_EXISTS", 409, "This order already has an active shipment."
        ) from None

    if courier == Courier.MANUAL:
        with transaction.atomic():
            shipment.status = "booked"
            shipment.tracking_code = tracking_code[:64]
            shipment.save_with_version(shipment.version)
            _event(shipment, "booked", "", "staff", note or "Manual shipment")
            audit.record("fulfillment.shipment.created", "shipment", str(shipment.pk))
            _publish(shipment, "created")
        return shipment

    try:  # network call outside any transaction; the pending row already guards duplicates
        booking = get_courier(courier).create_consignment(
            BookingRequest(info.number, info.customer_name, info.phone, info.address, cod, note)
        )
    except ApiError as exc:
        with transaction.atomic():
            shipment.status = "failed"
            shipment.failure_reason = exc.detail[:255]
            shipment.save_with_version(shipment.version)
            _event(shipment, "failed", "", "system", exc.detail)
        raise
    with transaction.atomic():
        shipment.status = "booked"
        shipment.consignment_id = booking.consignment_id
        shipment.tracking_code = booking.tracking_code
        shipment.save_with_version(shipment.version)
        _event(shipment, "booked", "", "system", f"Booked with {courier}")
        audit.record(
            "fulfillment.shipment.created",
            "shipment",
            str(shipment.pk),
            after={"courier": courier, "consignment_id": booking.consignment_id},
        )
        _publish(shipment, "created")
    return shipment


def _advance_order(shipment: Shipment, status: str) -> str:
    """Move the order along; returns a note when it could not follow."""
    target = {"in_transit": "shipped", "delivered": "delivered", "returned": "returned"}.get(status)
    if target is None:
        return ""
    info = ordering.get_order_info(shipment.order_id)
    if info is None or info.status == target:
        return ""
    steps = (
        ["shipped", "delivered"] if target == "delivered" and info.status == "packed" else [target]
    )
    try:
        for step in steps:
            ordering.transition_order(shipment.order_id, step, f"Courier: {shipment.courier}")
    except ApiError as exc:
        logger.warning("order %s could not follow shipment: %s", shipment.order_id, exc.code)
        return f"Order not moved to {target}: {exc.code}"
    return ""


def apply_status(
    shipment_id,
    status: str,
    *,
    raw: str = "",
    source: str,
    note: str = "",
    dedupe_key: str | None = None,
    cod_collected: Decimal | None = None,
) -> tuple[Shipment, bool]:
    """Record a status update; returns (shipment, applied). `applied` is False for a duplicate
    delivery of the same event. Updates that do not fit the lifecycle are logged but not applied
    to the shipment (a delivered parcel can only still be returned; final states are final)."""
    with transaction.atomic():
        shipment = Shipment.objects.select_for_update().get(pk=shipment_id)
        try:
            with transaction.atomic():
                event = _event(shipment, status, raw, source, note, dedupe_key)
        except IntegrityError:
            return shipment, False  # same dedupe_key seen before
        current = shipment.status
        fits = current not in FINAL and not (current == "delivered" and status != "returned")
        if fits and RANK[status] >= RANK[current] and status != current:
            pass
        else:
            if not fits or RANK[status] < RANK[current]:
                event.note = (note + f" [ignored: shipment is {current}]").strip()[:255]
                event.save(update_fields=["note"])
            return shipment, True
        before = current
        shipment.status = status
        if status == "delivered" and shipment.cod_amount:
            collected = cod_collected if cod_collected is not None else shipment.cod_amount
            shipment.cod_collected = min(max(collected, Decimal("0")), shipment.cod_amount)
        shipment.save_with_version(shipment.version)
        problem = _advance_order(shipment, status)
        if problem:
            event.note = problem[:255]
            event.save(update_fields=["note"])
        audit.record(
            f"fulfillment.shipment.{status}",
            "shipment",
            str(shipment.pk),
            before={"status": before},
            after={"status": status},
        )
        _publish(shipment, status)
    return shipment, True


def staff_update_status(actor, shipment, status: str, note: str = "") -> Shipment:
    if shipment.courier != Courier.MANUAL:
        raise ApiError("SHIPMENT_NOT_MANUAL", 409, "Courier shipments are updated by the courier.")
    shipment, _ = apply_status(shipment.pk, status, source="staff", note=note)
    return Shipment.objects.get(pk=shipment.pk)


def apply_courier_update(update: CourierUpdate, courier: str, dedupe_key: str) -> bool:
    """Webhook entry: unknown consignments are ignored; duplicates are no-ops."""
    shipment = Shipment.objects.filter(
        courier=courier, consignment_id=update.consignment_id
    ).first()
    if shipment is None or shipment.status == "failed":
        return False
    _, applied = apply_status(
        shipment.pk,
        update.status,
        raw=update.raw_status,
        source="webhook",
        note=update.note,
        dedupe_key=dedupe_key,
        cod_collected=update.cod_collected,
    )
    return applied


def record_remittance(shipment_id, amount: Decimal, note: str = "") -> Shipment:
    """The courier paid out `amount` of the collected cash to the shop."""
    with transaction.atomic():
        shipment = Shipment.objects.select_for_update().get(pk=shipment_id)
        if shipment.cod_remitted + amount > shipment.cod_collected:
            raise ApiError(
                "COD_REMITTANCE_EXCEEDS_COLLECTED",
                409,
                "Remitted cash cannot exceed the cash collected.",
                {"collected": str(shipment.cod_collected), "remitted": str(shipment.cod_remitted)},
            )
        before = shipment.cod_remitted
        shipment.cod_remitted = before + amount
        shipment.save_with_version(shipment.version)
        _event(shipment, shipment.status, "", "staff", note or f"COD remitted: {amount}")
        audit.record(
            "fulfillment.shipment.cod_remitted",
            "shipment",
            str(shipment.pk),
            before={"cod_remitted": str(before)},
            after={"cod_remitted": str(shipment.cod_remitted)},
        )
        publish_event(
            "shipment.cod_remitted",
            1,
            "shipment",
            shipment.pk,
            {"shipment_id": shipment.pk, "order_id": shipment.order_id, "amount": amount},
        )
    return shipment
