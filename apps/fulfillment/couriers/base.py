"""Courier port: what the rest of fulfillment needs from a delivery company."""

import hmac
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from apps.kernel.errors import ApiError


@dataclass(frozen=True)
class BookingRequest:
    reference: str  # our order number / invoice
    name: str
    phone: str
    address: str
    cod_amount: Decimal
    note: str = ""


@dataclass(frozen=True)
class Booking:
    consignment_id: str
    tracking_code: str


@dataclass(frozen=True)
class CourierUpdate:
    consignment_id: str
    raw_status: str
    status: str  # our ShipmentStatus value
    event_id: str = ""  # the courier's event id when it sends one
    cod_collected: Decimal | None = None
    note: str = ""


class CourierClient(Protocol):
    name: str

    def create_consignment(self, request: BookingRequest) -> Booking: ...

    def webhook_authentic(self, headers) -> bool: ...

    def parse_webhook(self, body: dict) -> CourierUpdate | None: ...


class CourierNotConfigured(ApiError):
    def __init__(self, courier: str) -> None:
        super().__init__("COURIER_NOT_CONFIGURED", 503, f"{courier} credentials are not set.")


class CourierFailed(ApiError):
    def __init__(self, courier: str, detail: str = "") -> None:
        super().__init__("COURIER_ERROR", 502, f"{courier} rejected the request. {detail}".strip())


def secrets_match(supplied: str, expected: str) -> bool:
    """Constant-time shared-secret check; an unset secret never matches (fails closed)."""
    return bool(expected) and hmac.compare_digest(supplied.encode(), expected.encode())


def to_decimal(value) -> Decimal | None:
    try:
        return None if value in (None, "") else Decimal(str(value))
    except ArithmeticError:
        return None
