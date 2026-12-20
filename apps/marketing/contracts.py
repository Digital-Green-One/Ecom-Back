"""Public surface of the marketing module. Nothing else needs it today; events arrive through
`marketing.handlers`."""

from apps.marketing import selectors


def public_config() -> list[dict]:
    """Enabled providers' public ids, for the storefront to load its pixels."""
    return [
        {"provider": r.provider, "public_id": r.public_id, "extra": r.extra}
        for r in selectors.enabled_providers()
    ]
