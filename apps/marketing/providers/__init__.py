"""Server-side conversion providers. Adding a platform = one small module that subclasses
`Provider` and calls `register(...)`; the handler and the admin API pick it up from `REGISTRY`.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class PurchaseLine:
    product_id: str
    variant_id: str
    qty: int
    unit_price: str


@dataclass(frozen=True)
class PurchaseEvent:
    order_id: str
    event_id: str  # stable (`order-<order_id>`): the browser pixel uses the same id to dedupe
    number: str
    value: str
    currency: str
    email: str
    phone: str
    lines: tuple[PurchaseLine, ...]
    public_id: str  # Pixel / GA4 id of the provider this event goes to
    extra: str = ""


class Provider:
    key = ""
    server_side = False  # True once `send_purchase` really calls the platform's API
    token_setting = ""  # name of the Django setting holding the server-side token
    public_id_pattern = re.compile(r".*")
    public_id_hint = ""

    def token(self) -> str:
        from django.conf import settings

        return getattr(settings, self.token_setting, "") if self.token_setting else ""

    def server_side_configured(self) -> bool:
        return self.server_side and bool(self.token())

    def send_purchase(self, event: PurchaseEvent) -> None:
        """Send one purchase. May raise; the caller logs and swallows."""


REGISTRY: dict[str, Provider] = {}


def register(provider: Provider) -> Provider:
    REGISTRY[provider.key] = provider
    return provider


from apps.marketing.providers import google, meta, tiktok  # noqa: E402,F401  (registers)
