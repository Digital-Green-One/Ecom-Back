import pytest

from apps.catalog import identifiers

ALPHABET = set("ABCDEFGHJKMNPQRSTVWXYZ23456789")


def test_product_code_shape():
    codes = {identifiers.new_product_code() for _ in range(200)}
    assert len(codes) > 190
    for code in codes:
        assert len(code) == 8 and code[0] == "P" and set(code[1:]) <= ALPHABET


@pytest.mark.parametrize(
    ("color", "size", "expected"),
    [
        ("Dark Blue", "M", "PABC12345-DARM"),
        ("", "", "PABC12345-VAR"),
        ("red", "", "PABC12345-RED"),
        ("", "xl", "PABC12345-XL"),
        ("  b-l/u.e ", "2 XL", "PABC12345-BLU2XL"),
        ("!!!", "..", "PABC12345-VAR"),
    ],
)
def test_variant_sku(color, size, expected):
    assert identifiers.variant_sku("PABC12345", color, size) == expected
