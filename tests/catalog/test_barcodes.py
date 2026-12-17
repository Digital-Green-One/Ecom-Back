import pytest

from apps.catalog import barcodes
from apps.catalog.models import BarcodeCounter
from apps.kernel.errors import ApiError

pytestmark = [pytest.mark.db, pytest.mark.django_db]


@pytest.mark.parametrize(
    ("first12", "digit"), [("590123412345", "7"), ("400638133393", "1"), ("200000000001", "5")]
)
def test_check_digit_vectors(first12, digit):
    assert barcodes.ean13_check_digit(first12) == digit


@pytest.mark.parametrize("bad", ["", "12345", "59012341234a", "5901234123456"])
def test_check_digit_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        barcodes.ean13_check_digit(bad)


def test_allocate_100_unique_and_valid():
    codes = [barcodes.allocate_barcode() for _ in range(100)]
    assert len(set(codes)) == 100
    for code in codes:
        assert len(code) == 13 and code.isdigit() and code.startswith("200")
        assert barcodes.ean13_check_digit(code[:12]) == code[12]


def test_counter_row_is_single():
    first = barcodes.allocate_barcode()
    assert first[3:12] == "000000001"
    assert BarcodeCounter.objects.get(id=1).next_value == 2
    assert BarcodeCounter.objects.count() == 1


def test_allocate_recreates_missing_counter():
    BarcodeCounter.objects.all().delete()
    assert barcodes.allocate_barcode()[3:12] == "000000001"


def test_exhausted_range_raises_api_error():
    BarcodeCounter.objects.filter(id=1).update(next_value=1_000_000_000)
    with pytest.raises(ApiError) as exc:
        barcodes.allocate_barcode()
    assert exc.value.code == "BARCODE_RANGE_EXHAUSTED"
    assert exc.value.status == 409
