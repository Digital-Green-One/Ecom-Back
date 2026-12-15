"""Mobile-number normalisation to E.164. Pure: no database, no Django models."""

import re

import phonenumbers

# Bengali digits U+09E6..U+09EF -> ASCII, so "০১৭১২৩৪৫৬৭৮" parses like "01712345678".
_BENGALI_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


# Digits with an optional leading "+" and the usual separators; no letters, extensions or schemes.
_ALLOWED = re.compile(r"^\+?[0-9\s().\-]+$")
_MOBILE_TYPES = {
    phonenumbers.PhoneNumberType.MOBILE,
    phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE,
}


def normalize_mobile(raw: str, default_region: str = "BD") -> str:
    """Return `raw` as an E.164 string (e.g. "+8801712345678").

    Accepts national ("01712345678"), international ("+880 1712-345678", "8801712345678") and
    Bengali-digit forms. Raises `ValueError` for anything that is not a valid phone number
    (including empty input), contains letters or an extension, or is not a mobile number
    (landlines are rejected), so callers need only one exception type.
    """
    if not isinstance(raw, str):
        raise ValueError("mobile must be a string")
    text = raw.translate(_BENGALI_DIGITS).strip()
    if not text:
        raise ValueError("mobile is required")
    if not _ALLOWED.fullmatch(text):
        raise ValueError("invalid mobile number: unexpected characters")
    try:
        number = phonenumbers.parse(text, default_region)
    except phonenumbers.NumberParseException as exc:
        raise ValueError(f"invalid mobile number: {exc}") from exc
    if not phonenumbers.is_valid_number(number):
        raise ValueError("invalid mobile number")
    if phonenumbers.number_type(number) not in _MOBILE_TYPES:
        raise ValueError("not a mobile number")
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
