"""Gateway callback intake: authenticate (adapter), reduce to an Outcome, apply idempotently."""

from urllib.parse import parse_qsl

from apps.kernel.errors import ApiError
from apps.payments import services
from apps.payments.gateways import NAMES, get_gateway
from apps.payments.gateways.base import Outcome


def _known(gateway: str):
    if gateway not in NAMES:
        raise ApiError("GATEWAY_UNSUPPORTED", 404, "Unknown gateway.")
    return get_gateway(gateway)


def handle(gateway: str, headers, raw_body: bytes) -> str:
    outcome = _known(gateway).parse_webhook(headers, raw_body)
    if outcome is None:
        return "ignored"
    return services.handle_outcome(gateway, outcome)


def handle_return(gateway: str, outcome: str, raw_body: bytes) -> str:
    """SSLCommerz: success posts the payment fields (re-queried like an IPN); fail/cancel are
    only hints from the browser, so they are applied as the gateway would report them."""
    client = _known(gateway)
    if gateway != "sslcommerz":
        return "received"  # Stripe: the signed webhook decides
    fields = dict(parse_qsl(raw_body.decode(errors="replace"), keep_blank_values=True))
    parsed = client.outcome_from_fields(fields)
    if parsed is None:
        return "ignored"
    if parsed.status != "succeeded" and outcome == "success":
        return "ignored"  # a failure claim on the success URL changes nothing
    result = services.handle_outcome(gateway, parsed)
    return result if result != "duplicate" else "applied"


__all__ = ["Outcome", "handle", "handle_return"]
