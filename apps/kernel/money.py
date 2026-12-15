"""Money value object: exact Decimal amount plus ISO-4217 currency, never float."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

CURRENCY_EXPONENTS: dict[str, int] = {"BDT": 2}
DEFAULT_CURRENCY = "BDT"
ARITHMETIC_PRECISION = 28


class CurrencyMismatch(ValueError):
    """Raised when combining or comparing amounts of different currencies."""


@contextmanager
def _exact_context() -> Iterator[None]:
    """Decimal context for arithmetic, independent of the ambient one."""
    with localcontext() as ctx:
        ctx.prec = ARITHMETIC_PRECISION
        ctx.rounding = ROUND_HALF_UP
        yield


@dataclass(frozen=True)
class Money:
    """An amount already at its currency's exponent.

    Build from untrusted input with `Money.of`, which quantizes. Direct construction only
    validates: `amount` must be a finite Decimal at the currency exponent. A currency with no
    registered exponent is accepted here (only the Decimal type is checked) so that values can
    be modelled for currencies we do not support; `Money.of` rejects them.
    """

    amount: Decimal
    currency: str = DEFAULT_CURRENCY

    def __post_init__(self) -> None:
        if not isinstance(self.amount, Decimal):
            raise TypeError(f"amount must be a Decimal, got {type(self.amount).__name__}")
        if not self.amount.is_finite():
            raise ValueError("amount must be finite")
        exponent = CURRENCY_EXPONENTS.get(self.currency)
        if exponent is not None and self.amount.as_tuple().exponent != -exponent:
            raise ValueError(
                f"amount {self.amount} is not at the {self.currency} exponent ({exponent})"
            )
        if self.amount.is_zero() and self.amount.is_signed():
            object.__setattr__(self, "amount", abs(self.amount))

    @classmethod
    def of(cls, amount: int | str | Decimal, currency: str = DEFAULT_CURRENCY) -> "Money":
        """Parse and quantize untrusted input to the currency exponent.

        Rounding is half-up, which rounds halves away from zero for negatives too
        (-1.005 -> -1.01). Garbage, NaN and Infinity raise ValueError; a result that
        rounds to zero is always positive zero.
        """
        if isinstance(amount, (float, bool)):
            raise TypeError(f"amount must be int, str or Decimal, got {type(amount).__name__}")
        if currency not in CURRENCY_EXPONENTS:
            raise ValueError(f"unknown currency: {currency!r}")
        quantum = Decimal(1).scaleb(-CURRENCY_EXPONENTS[currency])
        try:
            with _exact_context():
                quantized = Decimal(amount).quantize(quantum, rounding=ROUND_HALF_UP)
        except InvalidOperation as exc:
            raise ValueError(f"invalid amount: {amount!r}") from exc
        return cls(quantized, currency)

    def _require_same_currency(self, other: "Money") -> None:
        if self.currency != other.currency:
            raise CurrencyMismatch(f"{self.currency} vs {other.currency}")

    def __add__(self, other: object) -> "Money":
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        with _exact_context():
            return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: object) -> "Money":
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        with _exact_context():
            return Money(self.amount - other.amount, self.currency)

    def __neg__(self) -> "Money":
        with _exact_context():
            return Money(-self.amount, self.currency)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        return self.amount < other.amount

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        return self.amount <= other.amount

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        return self.amount > other.amount

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        return self.amount >= other.amount

    def is_zero(self) -> bool:
        return self.amount == 0

    def __str__(self) -> str:
        return f"{self.amount} {self.currency}"
