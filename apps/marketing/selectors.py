"""Reads for the marketing module."""

from apps.marketing.models import SentEvent, TrackingProvider


def providers() -> list[TrackingProvider]:
    return list(TrackingProvider.objects.all())


def provider(key: str) -> TrackingProvider | None:
    return TrackingProvider.objects.filter(provider=key).first()


def enabled_providers() -> list[TrackingProvider]:
    return list(TrackingProvider.objects.filter(enabled=True))


def already_sent(provider_key: str, event_id: str) -> bool:
    return SentEvent.objects.filter(provider=provider_key, event_id=event_id).exists()
