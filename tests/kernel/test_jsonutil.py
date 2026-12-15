from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from apps.kernel.jsonutil import to_jsonable


def test_to_jsonable_converts_decimal_uuid_and_datetime():
    value = {"a": Decimal("1.50"), "u": UUID(int=1), "t": datetime(2026, 1, 1, tzinfo=UTC)}
    assert to_jsonable(value) == {
        "a": "1.50",
        "u": "00000000-0000-0000-0000-000000000001",
        "t": "2026-01-01T00:00:00Z",
    }


def test_to_jsonable_rejects_unserialisable_types():
    with pytest.raises(TypeError, match="not JSON serialisable"):
        to_jsonable(object())
    with pytest.raises(TypeError):
        to_jsonable({"nested": {1, 2}})


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_to_jsonable_rejects_nan_and_infinity(bad):
    with pytest.raises(ValueError, match="NaN or Infinity"):
        to_jsonable({"x": bad})
