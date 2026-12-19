"""Public surface of content for other modules: registered system settings (typed, with defaults).
Everything else is read over the public API."""

from apps.content import selectors

__all__ = ["get_setting", "public_settings"]


def get_setting(key: str):
    """The current value of a registered setting (its default when never edited).
    Unknown key: ApiError SETTING_NOT_FOUND."""
    return selectors.setting_value(key)


def public_settings() -> dict:
    return selectors.public_settings()
