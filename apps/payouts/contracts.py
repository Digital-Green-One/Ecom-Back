"""Public surface of payouts. Other modules never touch payouts internals: payouts announces
`payout.item_paid` (accounting posts it) and `withdrawal.*` events through the outbox. The one
read other modules may want is the display-only currency conversion; money stays BDT."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from apps.kernel.money import Money
from apps.payouts import selectors

__all__ = ["DisplayAmount", "convert_for_display"]


@dataclass(frozen=True)
class DisplayAmount:
    currency: str
    amount: Decimal
    rate: Decimal  # BDT per 1 unit of `currency`
    effective_from: datetime


def convert_for_display(amount: Money, currency: str) -> DisplayAmount | None:
    """Show a BDT amount in another currency. Display only (never stored or charged); None when
    staff have not entered a rate for it."""
    if amount.currency != "BDT":
        raise ValueError("only BDT amounts can be converted for display")
    found = selectors.convert(amount.amount, currency)
    return None if found is None else DisplayAmount(**found)
