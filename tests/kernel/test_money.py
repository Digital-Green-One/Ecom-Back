from decimal import Decimal, getcontext, localcontext

import pytest
from hypothesis import given
from hypothesis import strategies as st

from apps.kernel.money import CURRENCY_EXPONENTS, CurrencyMismatch, Money

pytestmark = pytest.mark.unit

paisa_amounts = st.decimals(
    min_value=Decimal("-1000000000"), max_value=Decimal("1000000000"), places=2
)


def test_bdt_exponent_is_two():
    assert CURRENCY_EXPONENTS == {"BDT": 2}


def test_of_rounds_half_up():
    assert Money.of("10.005").amount == Decimal("10.01")
    assert Money.of("-10.005").amount == Decimal("-10.01")


def test_of_rounds_down_below_half():
    assert Money.of("10.004").amount == Decimal("10.00")


def test_of_defaults_to_bdt_and_accepts_int_and_decimal():
    assert Money.of(5).currency == "BDT"
    assert Money.of(Decimal("1.5")).amount == Decimal("1.50")


def test_of_rejects_float():
    with pytest.raises(TypeError):
        Money.of(1.5)


def test_of_rejects_unknown_currency():
    with pytest.raises(ValueError):
        Money.of("1", "USD")


def test_direct_construction_requires_decimal():
    with pytest.raises(TypeError):
        Money(1, "BDT")
    with pytest.raises(TypeError):
        Money(1.5, "BDT")


def test_direct_construction_requires_amount_at_exponent():
    with pytest.raises(ValueError):
        Money(Decimal("1"), "BDT")
    with pytest.raises(ValueError):
        Money(Decimal("1.001"), "BDT")


def test_direct_construction_rejects_non_finite():
    with pytest.raises(ValueError):
        Money(Decimal("NaN"), "BDT")


def test_add_and_sub():
    assert Money.of(1) + Money.of(2) == Money.of(3)
    assert Money.of(5) - Money.of(2) == Money.of(3)


def test_neg_and_is_zero():
    assert -Money.of(3) == Money.of(-3)
    assert Money.of(0).is_zero()
    assert not Money.of("0.01").is_zero()


def test_comparisons():
    assert Money.of(1) < Money.of(2)
    assert Money.of(1) <= Money.of(1)
    assert Money.of(2) > Money.of(1)
    assert Money.of(2) >= Money.of(2)
    assert not Money.of(2) < Money.of(1)


def test_str():
    assert str(Money.of(1000)) == "1000.00 BDT"


def test_mismatched_currency_raises():
    other = Money(Decimal("1.00"), "XXX")
    with pytest.raises(CurrencyMismatch):
        Money.of(1) + other
    with pytest.raises(CurrencyMismatch):
        Money.of(1) - other
    with pytest.raises(CurrencyMismatch):
        _ = Money.of(1) < other


def test_currency_mismatch_is_value_error():
    assert issubclass(CurrencyMismatch, ValueError)


def test_arithmetic_with_non_money_is_not_supported():
    with pytest.raises(TypeError):
        Money.of(1) + 1


@given(a=paisa_amounts, b=paisa_amounts)
def test_add_then_sub_roundtrips(a, b):
    ma, mb = Money.of(a), Money.of(b)
    assert (ma + mb) - mb == ma


@given(a=st.integers(-(10**9), 10**9), b=st.integers(-(10**9), 10**9))
def test_add_then_sub_roundtrips_for_integers(a, b):
    ma, mb = Money.of(a), Money.of(b)
    assert (ma + mb) - mb == ma


@pytest.mark.parametrize("bad", ["abc", "", "1e999999999", "NaN", "Infinity"])
def test_of_rejects_garbage_with_value_error(bad):
    with pytest.raises(ValueError):
        Money.of(bad)


@pytest.mark.parametrize("raw", ["-0.001", "-0.004"])
def test_negative_rounding_to_zero_is_positive_zero(raw):
    money = Money.of(raw)
    assert money == Money(Decimal("0.00"))
    assert "-" not in str(money)
    assert str(money) == "0.00 BDT"


def test_negation_of_zero_is_positive_zero():
    assert str(-Money(Decimal("0.00"))) == "0.00 BDT"
    assert str(Money(Decimal("-0.00"))) == "0.00 BDT"


def test_half_up_away_from_zero_for_negatives():
    assert Money.of("-1.005").amount == Decimal("-1.01")


def test_arithmetic_ignores_ambient_precision():
    with localcontext():
        getcontext().prec = 3
        total = Money.of("100000.00") + Money.of("0.01")
        diff = Money.of("100000.01") - Money.of("0.01")
        neg = -Money.of("100000.01")
    assert total.amount == Decimal("100000.01")
    assert diff.amount == Decimal("100000.00")
    assert neg.amount == Decimal("-100000.01")
