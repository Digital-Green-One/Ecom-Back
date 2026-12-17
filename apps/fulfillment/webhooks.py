"""Courier webhook intake: authenticate, parse, dedupe, apply."""

import hashlib
import json

from apps.fulfillment import services
from apps.fulfillment.couriers import get_courier
from apps.kernel.errors import ApiError

SUPPORTED = ("steadfast", "pathao")


def handle(courier: str, headers, raw_body: bytes) -> dict:
    if courier not in SUPPORTED:
        raise ApiError("COURIER_NOT_FOUND", 404, "Unknown courier.")
    client = get_courier(courier)
    if not client.webhook_authentic(headers):
        raise ApiError("WEBHOOK_UNAUTHORIZED", 401, "Bad webhook credentials.")
    try:
        body = json.loads(raw_body)
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        raise ApiError("VALIDATION_ERROR", 400, "Body must be a JSON object.") from None
    update = client.parse_webhook(body)
    if update is None:
        return {"status": "ignored"}
    token = update.event_id or hashlib.sha256(raw_body).hexdigest()[:40]
    applied = services.apply_courier_update(update, courier, f"{courier}:{token}")
    return {"status": "applied" if applied else "duplicate_or_unknown"}
