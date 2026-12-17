"""Gateway registry. Tests swap whole adapters via `override`; nothing here calls out on import."""

from apps.payments.gateways.base import PaymentGateway
from apps.payments.gateways.http import UrllibClient
from apps.payments.gateways.sslcommerz import SslcommerzGateway
from apps.payments.gateways.stripe import StripeGateway

NAMES = ("sslcommerz", "stripe")
_overrides: dict[str, PaymentGateway] = {}


def get_gateway(name: str) -> PaymentGateway:
    if name in _overrides:
        return _overrides[name]
    return {"sslcommerz": SslcommerzGateway, "stripe": StripeGateway}[name](UrllibClient())


def override(name: str, gateway: PaymentGateway | None) -> None:
    if gateway is None:
        _overrides.pop(name, None)
    else:
        _overrides[name] = gateway
