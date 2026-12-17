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
    "order.created": "booked",
    "order.updated": "booked",
    "order.pickup-requested": "booked",
    "order.assigned-for-pickup": "booked",
    "order.picked": "in_transit",
    "order.pickup-failed": "booked",
    "order.at-the-sorting-hub": "in_transit",
    "order.in-transit": "in_transit",
    "order.received-at-last-mile-hub": "in_transit",
    "order.assigned-for-delivery": "in_transit",
    "order.delivery-failed": "on_hold",
    "order.on-hold": "on_hold",
    "order.delivered": "delivered",
    "order.partial-delivery": "delivered",
    "order.returned": "returned",
    "order.exchanged": "delivered",
    "order.cancelled": "cancelled",
}


class PathaoClient:
    name = "pathao"

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def _token(self) -> str:
        s = settings
        if not all(
            (s.PATHAO_CLIENT_ID, s.PATHAO_CLIENT_SECRET, s.PATHAO_USERNAME, s.PATHAO_PASSWORD)
        ):
            raise CourierNotConfigured(self.name)
        data = self.http.post_json(
            f"{s.PATHAO_BASE_URL}/aladdin/api/v1/issue-token",
            {
                "client_id": s.PATHAO_CLIENT_ID,
                "client_secret": s.PATHAO_CLIENT_SECRET,
                "username": s.PATHAO_USERNAME,
                "password": s.PATHAO_PASSWORD,
                "grant_type": "password",
            },
            {},
        )
        if not data.get("access_token"):
            raise CourierFailed(self.name, "no access token")
        return data["access_token"]

    def create_consignment(self, request: BookingRequest) -> Booking:
        if not settings.PATHAO_STORE_ID:
            raise CourierNotConfigured(self.name)
        try:
            token = self._token()
            data = self.http.post_json(
                f"{settings.PATHAO_BASE_URL}/aladdin/api/v1/orders",
                {
                    "store_id": int(settings.PATHAO_STORE_ID),
                    "merchant_order_id": request.reference,
                    "recipient_name": request.name,
                    "recipient_phone": request.phone,
                    "recipient_address": request.address,
                    "delivery_type": 48,
                    "item_type": 2,
                    "item_quantity": 1,
                    "item_weight": 0.5,
                    "amount_to_collect": int(request.cod_amount),
                    "special_instruction": request.note,
                },
                {"Authorization": f"Bearer {token}"},
            )
        except HttpError as exc:
            raise CourierFailed(self.name, str(exc)) from None
        consignment_id = (data.get("data") or {}).get("consignment_id")
        if not consignment_id:
            raise CourierFailed(self.name, "no consignment in response")
        return Booking(str(consignment_id), str(consignment_id))

    def webhook_authentic(self, headers) -> bool:
        return secrets_match(
            headers.get("X-PATHAO-Signature", "").strip(), settings.PATHAO_WEBHOOK_SECRET
        )

    def parse_webhook(self, body: dict) -> CourierUpdate | None:
        raw = str(body.get("event", "")).lower()
        status = STATUS_MAP.get(raw)
        if status is None or not body.get("consignment_id"):
            return None
        collected = to_decimal(body.get("collected_amount")) if status == "delivered" else None
        return CourierUpdate(
            str(body["consignment_id"]),
            raw,
            status,
            event_id=str(body.get("event_id", "")),
            cod_collected=collected,
        )
