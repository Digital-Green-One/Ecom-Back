"""Public surface of accounting. Postings come from outbox events (handlers.py); other modules
only need read access to balances."""

from decimal import Decimal

from apps.accounting import selectors

__all__ = ["account_balance"]


def account_balance(code: str) -> Decimal:
    """Signed balance (debit-normal accounts positive when debit-heavy) of the account `code`."""
    return selectors.account_balance(code)


def purchases_by_vendor(start, end) -> list[dict]:
    """Per vendor, purchases dated in range (inclusive): count, total, and paid/unpaid totals."""
    from django.db.models import Count, Q, Sum

    from apps.accounting.models import Purchase

    rows = (
        Purchase.objects.filter(purchased_on__gte=start, purchased_on__lte=end)
        .values("vendor__name")
        .annotate(
            n=Count("id"),
            amount=Sum("total"),
            paid_amount=Sum("total", filter=Q(paid=True)),
            unpaid_amount=Sum("total", filter=Q(paid=False)),
        )
        .order_by("-amount", "vendor__name")
    )
    return [
        {
            "vendor": r["vendor__name"],
            "purchases": r["n"],
            "total": r["amount"],
            "paid": r["paid_amount"],
            "unpaid": r["unpaid_amount"],
        }
        for r in rows
    ]
