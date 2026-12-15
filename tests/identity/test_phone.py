import pytest

from modules.identity.phone import normalize_mobile

pytestmark = pytest.mark.unit

E164 = "+8801712345678"


@pytest.mark.parametrize(
    "raw",
    [
        "01712345678",
        "+8801712345678",
        "8801712345678",
        "+880 1712-345678",
        "০১৭১২৩৪৫৬৭৮",  # Bengali digits
        "  01712345678 ",
        "+৮৮০১৭১২৩৪৫৬৭৮",  # Bengali digits after a "+"
    ],
)
def test_formats_normalise_to_e164(raw):
    assert normalize_mobile(raw) == E164


@pytest.mark.parametrize("raw", ["123", "", "   ", "abcdefghijk", "+880171234", "0171234567890123"])
def test_invalid_numbers_raise_value_error(raw):
    with pytest.raises(ValueError):
        normalize_mobile(raw)


def test_non_string_raises_value_error():
    with pytest.raises(ValueError):
        normalize_mobile(None)  # type: ignore[arg-type]


def test_default_region_can_be_overridden():
    assert normalize_mobile("(650) 253-0000", default_region="US") == "+16502530000"
