"""Meta Conversions API (server-side Purchase). Personal data is hashed (SHA-256 of the
lowercased, trimmed email / digits-only phone) before it leaves; raw PII is never sent."""

import hashlib
import json
import re
import time
import urllib.request

from django.conf import settings

from apps.marketing.providers import Provider, PurchaseEvent, register

GRAPH_URL = "https://graph.facebook.com/v21.0/{pixel_id}/events"
TIMEOUT_SECONDS = 5


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_email(email: str) -> str | None:
    email = (email or "").strip().lower()
    return _sha(email) if email else None


def hash_phone(phone: str) -> str | None:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("0"):  # Bangladesh national format
        digits = "880" + digits[1:]
    return _sha(digits) if digits else None


def post_json(url: str, payload: dict) -> None:
    """The one network call; tests replace it. Raises on any failure."""
    request = urllib.request.Request(  # noqa: S310 - fixed https Graph API host
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS):  # noqa: S310
        pass


def build_payload(event: PurchaseEvent, token: str, test_code: str = "") -> dict:
    user_data = {}
    if em := hash_email(event.email):
        user_data["em"] = [em]
    if ph := hash_phone(event.phone):
        user_data["ph"] = [ph]
    payload = {
        "data": [
            {
                "event_name": "Purchase",
                "event_time": int(time.time()),
                "event_id": event.event_id,
                "action_source": "website",
                "user_data": user_data,
                "custom_data": {
                    "value": float(event.value),
                    "currency": event.currency,
                    "order_id": event.number,
                    "content_type": "product_group",
                    "content_ids": [line.product_id for line in event.lines],
                    "contents": [
                        {
                            "id": line.product_id,
                            "quantity": line.qty,
                            "item_price": float(line.unit_price),
                        }  # fmt: skip
                        for line in event.lines
                    ],
                },
            }
        ],
        "access_token": token,
    }
    if test_code:
        payload["test_event_code"] = test_code
    return payload


class Meta(Provider):
    key = "meta"
    server_side = True
    token_setting = "META_CAPI_ACCESS_TOKEN"
    public_id_pattern = re.compile(r"^\d{5,20}$")
    public_id_hint = "digits only (your Meta Pixel id)"

    def send_purchase(self, event: PurchaseEvent) -> None:
        payload = build_payload(event, self.token(), settings.META_CAPI_TEST_EVENT_CODE)
        post_json(GRAPH_URL.format(pixel_id=event.public_id), payload)


register(Meta())
