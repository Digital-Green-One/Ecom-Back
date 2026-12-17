"""Public surface of accounting. Postings come from outbox events (handlers.py); other modules
only need read access to balances."""

from decimal import Decimal

from apps.accounting import selectors

__all__ = ["account_balance"]


def account_balance(code: str) -> Decimal:
    """Signed balance (debit-normal accounts positive when debit-heavy) of the account `code`."""
    return selectors.account_balance(code)
