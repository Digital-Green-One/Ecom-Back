"""Fiscal years and accounting periods.

Posting rule: an entry must fall inside a fiscal year (else NO_FISCAL_YEAR) and its period must be
open (else PERIOD_CLOSED). Event-driven postings (handlers) are never dropped: when their period is
closed or locked they post into the NEXT OPEN period, dated that period's first day, and the memo
records the original date and period. Manual entries, expenses, purchases and payroll are strict
and fail with PERIOD_CLOSED. A redelivered event (same source_key) stays a no-op either way.

Year-end close: revenue and expense balances of the year are zeroed by one `yearend:<id>` entry
dated the last day of the year against the `retained_earnings` account; the periods are then
closed. Reports leave closing entries out of profit and loss.
"""

from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum

from apps.accounting import roles
from apps.accounting.chart import account_for_role
from apps.accounting.models import AccountingPeriod, FiscalYear, JournalEntry, JournalLine
from apps.accounting.periodcalc import month_ranges
from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion

ZERO = Decimal("0.00")
CLOSING_PREFIX = "yearend:"


def is_closing_filter() -> Q:
    """Entries that are year-end closings or their reversals."""
    return Q(source_key__startswith=CLOSING_PREFIX) | Q(
        reverses__source_key__startswith=CLOSING_PREFIX
    )


def period_for(day: date) -> AccountingPeriod | None:
    return AccountingPeriod.objects.filter(start_date__lte=day, end_date__gte=day).first()


def resolve_posting_date(day: date, memo: str, *, shift_if_closed: bool) -> tuple[date, str]:
    """The (date, memo) an entry dated `day` is booked with, or an ApiError."""
    period = period_for(day)
    if period is None:
        raise ApiError("NO_FISCAL_YEAR", 409, f"No fiscal year covers {day}.")
    if period.status == "open":
        return day, memo
    if not shift_if_closed:
        raise ApiError("PERIOD_CLOSED", 409, f"Period {period.name} is {period.status}.")
    nxt = (
        AccountingPeriod.objects.filter(start_date__gt=day, status="open")
        .order_by("start_date")
        .first()
    )
    if nxt is None:
        raise ApiError(
            "PERIOD_CLOSED",
            409,
            f"Period {period.name} is {period.status}; no open period follows.",
        )
    note = f" [late posting: {day} ({period.name}) was {period.status}; booked in {nxt.name}]"
    return nxt.start_date, memo[: 255 - len(note)] + note


def create_fiscal_year(actor: Actor | None, name: str, start: date, end: date) -> FiscalYear:
    if end < start:
        raise ApiError("VALIDATION_ERROR", 400, "End date is before start date.")
    with transaction.atomic():
        if FiscalYear.objects.filter(start_date__lte=end, end_date__gte=start).exists():
            raise ApiError("FISCAL_YEAR_OVERLAP", 409, "Dates overlap an existing fiscal year.")
        if FiscalYear.objects.filter(name=name).exists():
            raise ApiError("FISCAL_YEAR_EXISTS", 409, "A fiscal year with this name exists.")
        fy = FiscalYear.objects.create(name=name, start_date=start, end_date=end)
        AccountingPeriod.objects.bulk_create(
            AccountingPeriod(fiscal_year=fy, number=n, name=label, start_date=a, end_date=b)
            for n, label, a, b in month_ranges(start, end)
        )
        audit.record(
            "accounting.fiscal_year.created", "fiscal_year", str(fy.pk), after={"name": name}
        )
    return fy


def ensure_fiscal_years(actor: Actor | None, start: date, end: date) -> int:
    """Create calendar-year fiscal years (FYyyyy) so every date in [start, end] is covered."""
    made = 0
    for year in range(start.year, end.year + 1):
        first, last = date(year, 1, 1), date(year, 12, 31)
        if not FiscalYear.objects.filter(start_date__lte=last, end_date__gte=first).exists():
            create_fiscal_year(actor, f"FY{year}", first, last)
            made += 1
    return made


def _change_period(actor: Actor, period_id, action: str) -> AccountingPeriod:
    target = {"close": "closed", "reopen": "open", "lock": "locked"}[action]
    with transaction.atomic():
        period = (
            AccountingPeriod.objects.select_for_update()
            .select_related("fiscal_year")
            .filter(pk=period_id)
            .first()
        )
        if period is None:
            raise ApiError("PERIOD_NOT_FOUND", 404, "Period not found.")
        admin = actor.has_role("admin")
        if action == "lock" and not admin:
            raise ApiError("FORBIDDEN", 403, "Only an admin can lock a period.")
        if period.status == "locked" and not admin:
            raise ApiError("FORBIDDEN", 403, "Only an admin can change a locked period.")
        if period.status == target:
            raise ApiError("PERIOD_STATE_UNCHANGED", 409, f"Period is already {target}.")
        if action == "lock" and period.status != "closed":
            raise ApiError("PERIOD_NOT_CLOSED", 409, "Close the period before locking it.")
        if action == "close" and period.status == "locked":
            raise ApiError("PERIOD_LOCKED", 409, "Unlock (reopen) the period first.")
        if action == "reopen" and period.fiscal_year.status == "closed":
            raise ApiError("FISCAL_YEAR_CLOSED", 409, "Reopen the fiscal year first.")
        before = period.status
        period.status = target
        try:
            period.save_with_version(period.version)
        except StaleVersion:
            raise ApiError("VERSION_CONFLICT", 412, "Period changed meanwhile.") from None
        audit.record(
            f"accounting.period.{action}",
            "accounting_period",
            str(period.pk),
            before={"status": before},
            after={"status": target},
        )
    return period


def close_period(actor, period_id):
    return _change_period(actor, period_id, "close")


def reopen_period(actor, period_id):
    return _change_period(actor, period_id, "reopen")


def lock_period(actor, period_id):
    return _change_period(actor, period_id, "lock")


def year_end_lines(fy: FiscalYear) -> list[tuple[str, Decimal, Decimal]]:
    """Lines that zero every revenue and expense account of the year into retained earnings."""
    rows = (
        JournalLine.objects.filter(
            entry__entry_date__gte=fy.start_date,
            entry__entry_date__lte=fy.end_date,
            account__type__in=("revenue", "expense"),
        )
        .exclude(entry__in=JournalEntry.objects.filter(is_closing_filter()))
        .values("account__code")
        .annotate(d=Sum("debit"), c=Sum("credit"))
        .order_by("account__code")
    )
    lines, debit, credit = [], ZERO, ZERO
    for r in rows:
        net = (r["d"] or ZERO) - (r["c"] or ZERO)  # debit balance positive
        if net > 0:  # clear a debit balance with a credit
            lines.append((r["account__code"], ZERO, net))
            credit += net
        elif net < 0:
            lines.append((r["account__code"], -net, ZERO))
            debit += -net
    if not lines:
        return []
    gap = debit - credit  # > 0: profit, credited to retained earnings
    if gap == 0:
        return lines
    re_code = account_for_role(roles.RETAINED_EARNINGS).code
    lines.append((re_code, ZERO, gap) if gap > 0 else (re_code, -gap, ZERO))
    return lines


def close_fiscal_year(actor: Actor, fy_id) -> FiscalYear:
    from apps.accounting import services

    with transaction.atomic():
        fy = FiscalYear.objects.select_for_update().filter(pk=fy_id).first()
        if fy is None:
            raise ApiError("FISCAL_YEAR_NOT_FOUND", 404, "Fiscal year not found.")
        if fy.status != "open":
            raise ApiError("FISCAL_YEAR_CLOSED", 409, "Fiscal year is already closed.")
        lines = year_end_lines(fy)
        entry = None
        if len(lines) >= 2:
            key, n = f"{CLOSING_PREFIX}{fy.pk}", 1
            while JournalEntry.objects.filter(source_key=key).exists():  # a reversed close
                n += 1
                key = f"{CLOSING_PREFIX}{fy.pk}:{n}"
            entry = services.post_entry(
                lines,
                f"Year-end closing {fy.name}",
                key,
                fy.end_date,
                actor.user_id,
            )
        fy.periods.filter(status="open").update(status="closed")
        fy.status = "closed"
        fy.closing_entry = entry
        fy.save_with_version(fy.version)
        audit.record(
            "accounting.fiscal_year.closed",
            "fiscal_year",
            str(fy.pk),
            after={"closing_entry": str(entry.pk) if entry else None},
        )
    return fy


def reopen_fiscal_year(actor: Actor, fy_id) -> FiscalYear:
    from apps.accounting import services

    with transaction.atomic():
        fy = FiscalYear.objects.select_for_update().filter(pk=fy_id).first()
        if fy is None:
            raise ApiError("FISCAL_YEAR_NOT_FOUND", 404, "Fiscal year not found.")
        if fy.status != "closed":
            raise ApiError("FISCAL_YEAR_OPEN", 409, "Fiscal year is not closed.")
        if fy.periods.filter(status="locked").exists():
            raise ApiError("PERIOD_LOCKED", 409, "A locked period blocks reopening the year.")
        fy.periods.filter(status="closed").update(status="open")
        if fy.closing_entry_id:
            services.reverse_entry(actor, fy.closing_entry_id, f"Reopen {fy.name}", fy.end_date)
        fy.status = "open"
        fy.save_with_version(fy.version)
        audit.record("accounting.fiscal_year.reopened", "fiscal_year", str(fy.pk))
    return fy
