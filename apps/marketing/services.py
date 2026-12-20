"""Writes for the marketing module. Services own transaction.atomic."""

import logging

from django.db import IntegrityError, transaction

from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.marketing import selectors
from apps.marketing.models import SentEvent, TrackingProvider
from apps.marketing.providers import REGISTRY, PurchaseEvent, PurchaseLine

logger = logging.getLogger(__name__)
EXTRA_PATTERN = r"^[A-Za-z0-9_\-/]*$"


def list_providers() -> list[TrackingProvider]:
    """Every known provider, creating missing rows on first use."""
    for key in REGISTRY:
        TrackingProvider.objects.get_or_create(provider=key)
    return selectors.providers()


def validate(key: str, enabled: bool, public_id: str, extra: str) -> None:
    import re

    prov = REGISTRY[key]
    if public_id and not prov.public_id_pattern.match(public_id):
        raise ApiError(
            "TRACKING_PUBLIC_ID_INVALID", 400, f"Public id must be {prov.public_id_hint}."
        )
    if enabled and not public_id:
        raise ApiError("TRACKING_PUBLIC_ID_REQUIRED", 400, "Set a public id before enabling.")
    if not re.match(EXTRA_PATTERN, extra):
        raise ApiError("TRACKING_EXTRA_INVALID", 400, "Extra may only use letters, digits, - _ /.")


def update_provider(actor: Actor, key: str, version: int, changes: dict) -> TrackingProvider:
    """Compare-and-set on `version`; a stale version raises StaleVersion (-> 412)."""
    if key not in REGISTRY:
        raise ApiError("TRACKING_PROVIDER_NOT_FOUND", 404, "Unknown tracking provider.")
    list_providers()
    row = selectors.provider(key)
    before = {k: getattr(row, k) for k in changes}
    for k, v in changes.items():
        setattr(row, k, v)
    validate(key, row.enabled, row.public_id, row.extra)
    with transaction.atomic():
        row.save_with_version(version)
        audit.record(
            f"marketing.provider.{key}.updated",
            "tracking_provider",
            str(row.pk),
            before={k: str(v) for k, v in before.items()},
            after={k: str(v) for k, v in changes.items()},
        )
    return row


def send_purchase(event_id: str, base: dict, lines: list[PurchaseLine]) -> None:
    """Deliver one purchase to every enabled server-side provider with a token. Each provider
    gets it at most once (`SentEvent`); failures are logged and swallowed, never raised."""
    for row in selectors.enabled_providers():
        prov = REGISTRY.get(row.provider)
        if prov is None or not prov.server_side_configured():
            continue
        if selectors.already_sent(prov.key, event_id):
            continue
        event = PurchaseEvent(
            event_id=event_id,
            lines=tuple(lines),
            public_id=row.public_id,
            extra=row.extra,
            **base,
        )
        try:
            prov.send_purchase(event)
        except Exception as exc:  # never break an order over an ad platform
            logger.warning("marketing: %s purchase %s failed: %s", prov.key, event_id, type(exc))
            continue
        try:
            with transaction.atomic():
                SentEvent.objects.create(provider=prov.key, event_id=event_id)
        except IntegrityError:
            pass
