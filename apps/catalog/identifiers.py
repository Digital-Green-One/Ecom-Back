"""Product codes and variant SKUs. Uniqueness is the DB's job; these only propose values."""

import re
import secrets

# base32-like alphabet without ambiguous characters (no 0/O, 1/I/L, U)
_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
_STRIP = re.compile(r"[^0-9A-Z]")


def new_product_code() -> str:
    return "P" + "".join(secrets.choice(_ALPHABET) for _ in range(7))


def _clean(text: str) -> str:
    return _STRIP.sub("", text.upper())


def variant_sku(product_code: str, color: str, size: str) -> str:
    """`<code>-<COL3><SIZE>`; `VAR` when both parts are empty after cleaning."""
    suffix = _clean(color)[:3] + _clean(size)
    return f"{product_code}-{suffix or 'VAR'}"
