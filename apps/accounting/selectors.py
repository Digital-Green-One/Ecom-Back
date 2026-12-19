"""Reads and reports. Balances are derived from journal lines; nothing is stored."""

from datetime import date
from decimal import Decimal

from django.db.models import Q, Sum

from apps.accounting import periods
from apps.accounting.models import (
    Account,
    AccountingPeriod,
    Employee,
    Expense,
    FiscalYear,
    JournalEntry,
    JournalLine,
    PayrollRun,
    PostingRule,
    Purchase,
    TaxCode,
    Vendor,
)

ZERO = Decimal("0.00")
DEBIT_NORMAL = ("asset", "expense")
CASH_CODES = ("1010", "1020")


def _sums(lines):
    row = lines.aggregate(d=Sum("debit"), c=Sum("credit"))
    return row["d"] or ZERO, row["c"] or ZERO


def account_balance(code: str, as_of: date | None = None) -> Decimal:
    acct = Account.objects.filter(code=code).first()
    if acct is None:
        return ZERO
    lines = JournalLine.objects.filter(account=acct)
    if as_of:
        lines = lines.filter(entry__entry_date__lte=as_of)
    d, c = _sums(lines)
    return d - c if acct.type in DEBIT_NORMAL else c - d


def trial_balance(as_of: date) -> dict:
    rows, total_d, total_c = [], ZERO, ZERO
    for acct in Account.objects.all():
        d, c = _sums(JournalLine.objects.filter(account=acct, entry__entry_date__lte=as_of))
        net = d - c
        debit, credit = (net, ZERO) if net >= 0 else (ZERO, -net)
        if debit or credit:
            rows.append({"code": acct.code, "name": acct.name, "debit": debit, "credit": credit})
            total_d += debit
            total_c += credit
    return {"as_of": as_of, "rows": rows, "total_debit": total_d, "total_credit": total_c}


def _not_closing() -> Q:
    """Excludes year-end closing entries (and their reversals) so a closed year keeps its P&L."""
    p = periods.CLOSING_PREFIX
    return ~(Q(entry__source_key__startswith=p) | Q(entry__reverses__source_key__startswith=p))


def profit_and_loss(start: date, end: date) -> dict:
    rows = []
    totals = {"revenue": ZERO, "expense": ZERO}
    for acct in Account.objects.filter(type__in=("revenue", "expense")):
        d, c = _sums(
            JournalLine.objects.filter(
                _not_closing(),
                account=acct,
                entry__entry_date__gte=start,
                entry__entry_date__lte=end,
            )
        )
        amount = c - d if acct.type == "revenue" else d - c
        if amount:
            rows.append({"code": acct.code, "name": acct.name, "type": acct.type, "amount": amount})
            totals[acct.type] += amount
    return {
        "start": start,
        "end": end,
        "rows": rows,
        "revenue": totals["revenue"],
        "expenses": totals["expense"],
        "net_profit": totals["revenue"] - totals["expense"],
    }


def daily_cash(day: date) -> dict:
    cash = JournalLine.objects.filter(account__code__in=CASH_CODES)
    opening = _sums(cash.filter(entry__entry_date__lt=day))
    moved = _sums(cash.filter(entry__entry_date=day))
    opening_bal = opening[0] - opening[1]
    return {
        "date": day,
        "opening": opening_bal,
        "inflow": moved[0],
        "outflow": moved[1],
        "closing": opening_bal + moved[0] - moved[1],
    }


def entries(start: date | None = None, end: date | None = None):
    qs = JournalEntry.objects.prefetch_related("lines__account")
    if start:
        qs = qs.filter(entry_date__gte=start)
    if end:
        qs = qs.filter(entry_date__lte=end)
    return qs


def search(qs, q: str | None, *fields: str):
    if not q:
        return qs
    cond = Q()
    for f in fields:
        cond |= Q(**{f"{f}__icontains": q})
    return qs.filter(cond)


def accounts():
    return Account.objects.all()


def account(account_id):
    return Account.objects.filter(pk=account_id).first()


def vendors():
    return Vendor.objects.order_by("-created_at")


def expenses():
    return Expense.objects.all()


def purchases():
    return Purchase.objects.all()


def employees():
    return Employee.objects.order_by("code")


def employee(employee_id):
    return Employee.objects.filter(pk=employee_id).first()


def payroll_runs():
    return PayrollRun.objects.prefetch_related("records").order_by("-created_at")


def fiscal_years():
    return FiscalYear.objects.prefetch_related("periods").order_by("start_date")


def period(period_id):
    return AccountingPeriod.objects.filter(pk=period_id).first()


def tax_codes():
    return TaxCode.objects.all()


def tax_code(tax_code_id):
    return TaxCode.objects.filter(pk=tax_code_id).first()


def posting_rules(*, history: bool = False, event_type: str | None = None):
    qs = PostingRule.objects.prefetch_related("lines")
    if not history:
        qs = qs.filter(active=True)
    return qs.filter(event_type=event_type) if event_type else qs


def rule_versions(rule_key: str):
    """Every version of one rule, newest first."""
    return (
        PostingRule.objects.prefetch_related("lines").filter(rule_key=rule_key).order_by("-version")
    )


def posting_rule(rule_id):
    return PostingRule.objects.prefetch_related("lines").get(pk=rule_id)


def fiscal_year(year_id):
    return FiscalYear.objects.filter(pk=year_id).first()
