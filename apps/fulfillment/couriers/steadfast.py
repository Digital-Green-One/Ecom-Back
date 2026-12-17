from django.conf import settings

from apps.fulfillment.couriers.base import (
    Booking,
    BookingRequest,
    CourierFailed,
    CourierNotConfigured,
    CourierUpdate,
    secrets_match,
    to_decimal,
)
from apps.fulfillment.couriers.http import HttpClient, HttpError

STATUS_MAP = {
    "pending": "booked",
    "in_review": "booked",
    "hold": "on_hold",
    "delivered": "delivered",
    "partial_delivered": "delivered",
    "delivered_approval_pending": "delivered",
    "partial_delivered_approval_pending": "delivered",
    "cancelled": "cancelled",
    "cancelled_approval_pending": "cancelled",
    "unknown": "in_transit",
    "unknown_approval_pending": "in_transit",
}


class SteadfastClient:
    name = "steadfast"

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def create_consignment(self, request: BookingRequest) -> Booking:
        key, secret = settings.STEADFAST_API_KEY, settings.STEADFAST_SECRET_KEY
        if not key or not secret:
            raise CourierNotConfigured(self.name)
        payload = {
            "invoice": request.reference,
            "recipient_name": request.name,
            "recipient_phone": request.phone,
            "recipient_address": request.address,
            "cod_amount": str(request.cod_amount),
            "note": request.note,
        }
        try:
            data = self.http.post_json(
                f"{settings.STEADFAST_BASE_URL}/create_order",
                payload,
                {"Api-Key": key, "Secret-Key": secret},
            )
        except HttpError as exc:
            raise CourierFailed(self.name, str(exc)) from None
        consignment = data.get("consignment") or {}
        if not consignment.get("consignment_id"):
            raise CourierFailed(self.name, "no consignment in response")
        return Booking(
            str(consignment["consignment_id"]), str(consignment.get("tracking_code", ""))
        )

    def webhook_authentic(self, headers) -> bool:
        supplied = headers.get("Authorization", "").removeprefix("Bearer ").strip()
        return secrets_match(supplied, settings.STEADFAST_WEBHOOK_TOKEN)

    def parse_webhook(self, body: dict) -> CourierUpdate | None:
        if body.get("notification_type") != "delivery_status" or not body.get("consignment_id"):
            return None  # e.g. tracking_update notifications carry no status change
        raw = str(body.get("status", "")).lower()
        status = STATUS_MAP.get(raw)
        if status is None:
            return None
        collected = to_decimal(body.get("cod_amount")) if status == "delivered" else None
        return CourierUpdate(
            str(body["consignment_id"]),
            raw,
            status,
            cod_collected=collected,
            note=str(body.get("tracking_message", ""))[:255],
        )
