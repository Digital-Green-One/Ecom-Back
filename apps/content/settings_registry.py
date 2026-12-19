"""Registered system settings: the single place that says which keys exist, their type, default
and whether anonymous visitors may read them. The database only stores edited values, so an
unknown key can be neither written nor leaked, and a missing row falls back to the default."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email

from apps.kernel.errors import ApiError


@dataclass(frozen=True)
class Definition:
    type: str  # string | int | decimal | bool | url | email
    default: Any
    public: bool
    description: str


def _d(type_: str, default, public: bool, description: str) -> Definition:
    return Definition(type_, default, public, description)


REGISTRY: dict[str, Definition] = {
    "site.name": _d(
        "string", "Retail Platform", True, "Store name shown in the header and emails."
    ),
    "site.tagline": _d("string", "", True, "Short line under the store name."),
    "contact.email": _d("email", "", True, "Public support email address."),
    "contact.phone": _d("string", "", True, "Public phone number."),
    "contact.address": _d("string", "", True, "Public store / office address."),
    "contact.hours": _d("string", "", True, "Opening hours, e.g. Sat-Thu 10:00-20:00."),
    "contact.whatsapp": _d("string", "", True, "WhatsApp number in international format."),
    "social.facebook": _d("url", "", True, "Facebook page URL."),
    "social.instagram": _d("url", "", True, "Instagram profile URL."),
    "social.youtube": _d("url", "", True, "YouTube channel URL."),
    "shop.shipping_notice": _d(
        "string", "", True, "Delivery notice shown at checkout and in the footer."
    ),
    "newsletter.double_opt_in": _d("bool", False, True, "Require email confirmation to subscribe."),
    "support.notify_email": _d("email", "", False, "Staff address alerted about new inquiries."),
}


def definition(key: str) -> Definition:
    try:
        return REGISTRY[key]
    except KeyError:
        raise ApiError("SETTING_NOT_FOUND", 404, f"Unknown setting {key}.") from None


def _invalid(key: str, why: str) -> ApiError:
    return ApiError("SETTING_INVALID", 400, f"{key}: {why}", {"key": key})


def coerce(key: str, raw: Any) -> Any:
    """Validate `raw` for `key` and return the value to store (decimals are kept as strings)."""
    d = definition(key)
    t = d.type
    if t == "bool":
        if not isinstance(raw, bool):
            raise _invalid(key, "expected true or false")
        return raw
    if t == "int":
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise _invalid(key, "expected a whole number")
        return raw
    if t == "decimal":
        try:
            value = Decimal(str(raw)).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise _invalid(key, "expected a decimal number") from None
        return str(value)
    if not isinstance(raw, str):
        raise _invalid(key, "expected text")
    text = raw.strip()
    if len(text) > 300:
        raise _invalid(key, "at most 300 characters")
    if text and t in ("url", "email"):
        try:
            (URLValidator(schemes=["http", "https"]) if t == "url" else validate_email)(text)
        except ValidationError:
            raise _invalid(key, f"not a valid {t}") from None
    return text
