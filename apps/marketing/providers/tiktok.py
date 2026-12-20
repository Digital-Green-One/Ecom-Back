"""TikTok Events API (server-side CompletePayment). Email and phone are SHA-256 hashed
(lowercased email / E.164 phone) before they leave; raw PII is never sent."""

import hashlib
import json
import re
import time
import urllib.request

from django.conf import settings

from apps.marketing.providers import Provider, PurchaseEvent, register
from apps.marketing.providers.meta import hash_email

EVENTS_URL = "https://business-api.tiktok.com/open_api/v1.3/event/track/"
TIMEOUT_SECONDS = 5


def hash_phone(phone: str) -> str | None:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("0"):  # Bangladesh national format
        digits = "880" + digits[1:]
    return hashlib.sha256(f"+{digits}".encode()).hexdigest() if digits else None


def post_json(url: str, payload: dict, token: str) -> None:
    """The one network call; tests replace it. Raises on any failure."""
    request = urllib.request.Request(  # noqa: S310 - fixed https TikTok host
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Access-Token": token},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        body = json.loads(response.read() or b"{}")
    if body.get("code", 0) != 0:  # TikTok answers HTTP 200 with an error code
        raise RuntimeError(f"tiktok events api error {body.get('code')}")


def build_payload(event: PurchaseEvent, test_code: str = "") -> dict:
    user = {}
    if em := hash_email(event.email):
        user["email"] = em
    if ph := hash_phone(event.phone):
        user["phone"] = ph
    payload = {
        "event_source": "web",
        "event_source_id": event.public_id,
        "data": [
            {
                "event": "CompletePayment",
                "event_time": int(time.time()),
                "event_id": event.event_id,
                "user": user,
                "properties": {
                    "currency": event.currency,
                    "value": float(event.value),
                    "content_type": "product",
                    "contents": [
                        {
                            "content_id": line.product_id,
                            "quantity": line.qty,
                            "price": float(line.unit_price),
                        }  # fmt: skip
                        for line in event.lines
                    ],
                },
            }
        ],
    }
    if test_code:
        payload["test_event_code"] = test_code
    return payload


class TikTok(Provider):
    key = "tiktok"
    server_side = True
    token_setting = "TIKTOK_EVENTS_ACCESS_TOKEN"
    public_id_pattern = re.compile(r"^[A-Za-z0-9]{8,30}$")
    public_id_hint = "letters and digits only (your TikTok Pixel id)"

    def send_purchase(self, event: PurchaseEvent) -> None:
        post_json(EVENTS_URL, build_payload(event, settings.TIKTOK_EVENTS_TEST_CODE), self.token())


register(TikTok())
