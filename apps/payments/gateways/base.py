"""Gateway port: what payments needs from a payment provider. Adapters are thin HTTP clients;
credentials come from settings only, and a blank credential means "not configured" (503)."""

import hmac
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from apps.kernel.errors import ApiError


class GatewayNotConfigured(ApiError):
    def __init__(self, name: str) -> None:
        super().__init__(
            "GATEWAY_NOT_CONFIGURED", 503, f"Payment gateway {name} is not configured."
        )


class GatewayFailed(ApiError):
    def __init__(self, name: str, detail: str = "") -> None:
        super().__init__("GATEWAY_ERROR", 502, f"Payment gateway {name} failed: {detail}"[:300])


class GatewayAuthError(ApiError):
    def __init__(self) -> None:
        super().__init__("WEBHOOK_UNAUTHORIZED", 401, "Bad webhook signature.")


@dataclass(frozen=True)
class SessionRequest:
    reference: str
    amount: Decimal
    currency: str
    order_number: str
    customer_name: str
    email: str
    phone: str
    address: str
    success_url: str
    fail_url: str
    cancel_url: str
    ipn_url: str
    description: str = ""  # shown to the payer; blank = "Order <order_number>"


@dataclass(frozen=True)
class Session:
    gateway_ref: str
    redirect_url: str


@dataclass(frozen=True)
class Outcome:
    """A verified gateway statement about one attempt."""

    event_id: str
    kind: str
    reference: str  # our tran_id
    status: str  # succeeded | failed | cancelled | expired | pending
    amount: Decimal | None = None
    currency: str = ""
    txn_id: str = ""


@dataclass(frozen=True)
class RefundRequest:
    reference: str
    txn_id: str
    amount: Decimal
    currency: str
    reason: str
    key: str


@dataclass(frozen=True)
class RefundResult:
    refund_id: str
    raw: dict = field(default_factory=dict)


class PaymentGateway(Protocol):
    name: str

    def create_session(self, request: SessionRequest) -> Session: ...

    def parse_webhook(self, headers, body: bytes) -> Outcome | None:
        """Authenticate (signature / re-query) and reduce to an Outcome; None = not relevant."""
        ...

    def refund(self, request: RefundRequest) -> RefundResult: ...


def secrets_match(a: str, b: str) -> bool:
    return bool(a) and hmac.compare_digest(a.encode(), b.encode())


def to_decimal(value) -> Decimal | None:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except Exception:
        return None
