"""EAN-13 barcodes from a single-row counter. Call inside the caller's transaction."""

from django.db import transaction

from apps.catalog.models import BarcodeCounter
from apps.kernel.errors import ApiError

PREFIX = "200"  # GS1 restricted-circulation range: in-store numbers
SERIAL_DIGITS = 9
MAX_SERIAL = 10**SERIAL_DIGITS - 1


def ean13_check_digit(first12: str) -> str:
    if len(first12) != 12 or not (first12.isascii() and first12.isdigit()):
        raise ValueError("EAN-13 needs exactly 12 digits")
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(first12))
    return str((10 - total % 10) % 10)


def allocate_barcode() -> str:
    """Take the next serial under a row lock; the increment rolls back with the caller."""
    with transaction.atomic():
        BarcodeCounter.objects.get_or_create(id=1, defaults={"next_value": 1})
        counter = BarcodeCounter.objects.select_for_update().get(id=1)
        serial = counter.next_value
        if serial > MAX_SERIAL:
            raise ApiError("BARCODE_RANGE_EXHAUSTED", 409, "the barcode serial range is used up")
        counter.next_value = serial + 1
        counter.save(update_fields=["next_value"])
    first12 = f"{PREFIX}{serial:0{SERIAL_DIGITS}d}"
    return first12 + ean13_check_digit(first12)
