"""Payout provider port. A provider receives an approved batch when finance starts processing it.

`manual` (default): nobody is called. Finance exports the batch, pays it through the bank or
mobile-money portal, then marks items paid (one by one, in bulk, or by importing the results file).
`gateway`: a disabled stub for a future disbursement API. With blank configuration it answers
503 PAYOUT_PROVIDER_NOT_CONFIGURED; even when configured it refuses (501) until an adapter exists,
so enabling the setting alone can never move money.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from django.conf import settings

from apps.kernel.errors import ApiError


@dataclass(frozen=True)
class SubmittedItem:
    item_id: str
    payee_name: str
    method: str
    account_ref: str
    amount: Decimal
    reference: str


@dataclass(frozen=True)
class Submission:
    provider_ref: str


class PayoutProvider(Protocol):
    code: str

    def submit(self, batch_number: str, items: list[SubmittedItem]) -> Submission: ...


class ManualProvider:
    code = "manual"

    def submit(self, batch_number: str, items: list[SubmittedItem]) -> Submission:
        return Submission(provider_ref=f"manual:{batch_number}")


class GatewayProvider:
    code = "gateway"

    def submit(self, batch_number: str, items: list[SubmittedItem]) -> Submission:
        if not (settings.PAYOUT_GATEWAY_BASE_URL and settings.PAYOUT_GATEWAY_API_KEY):
            raise ApiError(
                "PAYOUT_PROVIDER_NOT_CONFIGURED", 503, "The payout gateway is not configured."
            )
        raise ApiError(
            "PAYOUT_PROVIDER_NOT_IMPLEMENTED", 501, "No payout gateway adapter is installed yet."
        )


PROVIDERS: dict[str, PayoutProvider] = {"manual": ManualProvider(), "gateway": GatewayProvider()}


def get_provider(code: str) -> PayoutProvider:
    try:
        return PROVIDERS[code]
    except KeyError:
        raise ApiError(
            "PAYOUT_PROVIDER_UNKNOWN", 400, f"Unknown payout provider: {code}."
        ) from None
