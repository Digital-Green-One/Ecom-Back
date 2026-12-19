"""Public surface of content for other modules: registered system settings (typed, with defaults).
Everything else is read over the public API."""

import uuid

from apps.content import seeds, selectors

__all__ = ["get_setting", "public_settings"]


def get_setting(key: str):
    """The current value of a registered setting (its default when never edited).
    Unknown key: ApiError SETTING_NOT_FOUND."""
    return selectors.setting_value(key)


def public_settings() -> dict:
    return selectors.public_settings()


def seed_content(actors: dict[str, uuid.UUID], product_ids: dict[str, uuid.UUID]) -> dict[str, int]:
    """Dev-only demo pages, banners, FAQ, collections, posts, videos and settings (idempotent)."""
    return seeds.seed_content(actors, product_ids)
