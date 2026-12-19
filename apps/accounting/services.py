"""Accounting writes. Everything that moves money goes through `post_entry`, which validates that
debits equal credits, appends the entry and its lines, and is idempotent on `source_key` (so event
handlers and retried requests never double-post). Posted entries are never changed: `reverse_entry`
posts the mirror image instead.
"""

import uuid
from datetime import date
from decimal import Decimal

from django.db import IntegrityError, transaction

from apps.accounting import periods, tax
from apps.accounting.chart import create_account, update_account  # noqa: F401 (re-exported)
from apps.accounting.models import (
    Account,
    Employee,
    Expense,
    JournalEntry,
    JournalLine,
    PayrollRun,
    Purchase,
    SalaryRecord,
    TaxCode,
    Vendor,
)
from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion

CASH, GATEWAY, RECEIVABLE, INVENTORY = "1010", "1020", "1100", "1200"
PAYABLE, SALARIES_PAYABLE, DEDUCTIONS_PAYABLE, WALLET_LIABILITY = "2000", "2100", "2110", "2300"
SALES, SALES_RETURNS, SALARY_EXPENSE = "4000", "4100", "5100"
ZERO = Decimal("0.00")


def _account(code: str) -> Account:
    acct = Account.objects.filter(code=code, active=True).first()
    if acct is None:
        raise ApiError("ACCOUNT_NOT_FOUND", 400, f"Account {code} does not exist or is inactive.")
    if not acct.is_postable:
        raise ApiError("ACCOUNT_NOT_POSTABLE", 400, f"Account {code} is a header account.")
    return acct


def post_entry(
    lines: list[tuple],
    memo: str,
    source_key: str,
    entry_date: date,
    actor_id: uuid.UUID | None = None,
    reverses: JournalEntry | None = None,
    shift_if_closed: bool = False,
) -> JournalEntry:
    """Append a balanced entry; returns the existing one when `source_key` was already posted.

    The entry must fall in an open accounting period (see `periods`); `shift_if_closed` (event
    postings) books a closed period's entry in the next open period instead of failing."""
    existing = JournalEntry.objects.filter(source_key=source_key).first()
    if existing is not None:
        return existing
    tags = [(ln[3], Decimal(ln[4] or 0)) if len(ln) > 3 and ln[3] else (None, None) for ln in lines]
    lines = [(ln[0], Decimal(ln[1]), Decimal(ln[2])) for ln in lines]
    debit = sum((d for _, d, _ in lines), ZERO)
    credit = sum((k for _, _, k in lines), ZERO)
    if len(lines) < 2 or debit != credit or debit <= 0:
        raise ApiError("UNBALANCED_ENTRY", 400, "Debits must equal credits and be positive.")
    if any((d > 0) == (k > 0) or d < 0 or k < 0 for _, d, k in lines):
        raise ApiError("INVALID_LINE", 400, "Each line needs exactly one positive side.")
    accounts = {code: _account(code) for code in {c for c, _, _ in lines}}
    entry_date, memo = periods.resolve_posting_date(
        entry_date, memo, shift_if_closed=shift_if_closed
    )
    with transaction.atomic():
        try:
            with transaction.atomic():
                entry = JournalEntry.objects.create(
                    entry_date=entry_date,
                    memo=memo[:255],
                    source_key=source_key,
                    debit_total=debit,
                    credit_total=credit,
                    reverses=reverses,
                    actor_id=actor_id,
                )
        except IntegrityError:  # a concurrent identical posting won
            return JournalEntry.objects.get(source_key=source_key)
        JournalLine.objects.bulk_create(
            JournalLine(
                entry=entry, account=accounts[c], debit=d, credit=k, tax_code=tc, tax_amount=amt
            )
            for (c, d, k), (tc, amt) in zip(lines, tags, strict=True)
        )
    return entry


def post_manual(actor: Actor, lines, memo: str, entry_date: date, key: str) -> JournalEntry:
    """Manual journal; a line may carry (tax code string, tax amount) to tag a taxable line."""
    resolved = []
    for ln in lines:
        if len(ln) > 3 and ln[3]:
            tc = TaxCode.objects.filter(code=ln[3], active=True).first()
            if tc is None:
                raise ApiError("TAX_CODE_NOT_FOUND", 404, f"Tax code {ln[3]} not found.")
            ln = (*ln[:3], tc, ln[4])
        resolved.append(ln)
    lines = resolved
    with transaction.atomic():
        entry = post_entry(lines, memo, f"manual:{key}", entry_date, actor.user_id)
        audit.record(
            "accounting.entry.posted", "journal_entry", str(entry.pk), after={"memo": memo}
        )
    return entry


def reverse_entry(actor: Actor, entry_id: uuid.UUID, reason: str, today: date) -> JournalEntry:
    with transaction.atomic():
        original = JournalEntry.objects.select_for_update().filter(pk=entry_id).first()
        if original is None:
            raise ApiError("ENTRY_NOT_FOUND", 404, "Journal entry not found.")
        if original.reverses_id is not None:
            raise ApiError("ENTRY_IS_REVERSAL", 409, "A reversal cannot be reversed.")
        if JournalEntry.objects.filter(reverses=original).exists():
            raise ApiError("ENTRY_ALREADY_REVERSED", 409, "Entry was already reversed.")
        lines = [
            (ln.account.code, ln.credit, ln.debit, ln.tax_code, ln.tax_amount)
            for ln in original.lines.select_related("account", "tax_code")
        ]
        entry = post_entry(
            lines, f"Reversal: {reason}", f"reversal:{original.pk}", today, actor.user_id, original
        )
        audit.record(
            "accounting.entry.reversed", "journal_entry", str(original.pk), after={"reason": reason}
        )
    return entry


def create_vendor(actor: Actor, **data) -> Vendor:
    with transaction.atomic():
        vendor = Vendor.objects.create(**data)
        audit.record(
            "accounting.vendor.created", "vendor", str(vendor.pk), after={"name": vendor.name}
        )
    return vendor


def _vat_split(tax_code: str | None, kind: str, gross: Decimal, day: date):
    """(tax code row or None, VAT inside the VAT-inclusive `gross`)."""
    if not tax_code:
        return None, ZERO
    tc = tax.get_by_code(tax_code, kind, day)
    return tc, tax.vat_inclusive(gross, tc.rate)


def record_expense(
    actor: Actor, spent_on, account_code, amount, vendor_id, memo, tax_code=None
) -> Expense:
    """Dr expense account (net) and input VAT, Cr cash (gross; `amount` includes any VAT)."""
    acct = _account(account_code)
    if acct.type != "expense":
        raise ApiError("NOT_AN_EXPENSE_ACCOUNT", 400, "Choose an expense account.")
    vendor = _vendor(vendor_id)
    tc, vat = _vat_split(tax_code, "input", amount, spent_on)
    with transaction.atomic():
        key = uuid.uuid4()
        lines = [(acct.code, amount - vat, ZERO, tc, vat) if tc else (acct.code, amount, ZERO)]
        if vat > 0:
            lines.append((tax.vat_account(tc).code, vat, ZERO))
        lines.append((CASH, ZERO, amount))
        entry = post_entry(lines, memo or "Expense", f"expense:{key}", spent_on, actor.user_id)
        row = Expense.objects.create(
            spent_on=spent_on,
            account=acct,
            vendor=vendor,
            amount=amount,
            memo=memo,
            entry=entry,
            tax_code=tc,
            vat_amount=vat,
            actor_id=actor.user_id,
        )
        audit.record(
            "accounting.expense.recorded", "expense", str(row.pk), after={"amount": amount}
        )
    return row


def _vendor(vendor_id) -> Vendor | None:
    if vendor_id is None:
        return None
    vendor = Vendor.objects.filter(pk=vendor_id, active=True).first()
    if vendor is None:
        raise ApiError("VENDOR_NOT_FOUND", 404, "Vendor not found.")
    return vendor


def record_purchase(
    actor: Actor, vendor_id, purchased_on, total, reference, paid, tax_code=None
) -> Purchase:
    """Dr inventory (net) and input VAT, Cr cash (paid) or payable (gross `total`)."""
    vendor = _vendor(vendor_id)
    if vendor is None:
        raise ApiError("VENDOR_NOT_FOUND", 404, "Vendor not found.")
    tc, vat = _vat_split(tax_code, "input", total, purchased_on)
    with transaction.atomic():
        credit_to = CASH if paid else PAYABLE
        lines = [(INVENTORY, total - vat, ZERO, tc, vat) if tc else (INVENTORY, total, ZERO)]
        if vat > 0:
            lines.append((tax.vat_account(tc).code, vat, ZERO))
        lines.append((credit_to, ZERO, total))
        entry = post_entry(
            lines,
            f"Purchase {reference}".strip(),
            f"purchase:{uuid.uuid4()}",
            purchased_on,
            actor.user_id,
        )
        row = Purchase.objects.create(
            vendor=vendor,
            purchased_on=purchased_on,
            reference=reference,
            total=total,
            paid=paid,
            entry=entry,
            tax_code=tc,
            vat_amount=vat,
            actor_id=actor.user_id,
        )
        audit.record(
            "accounting.purchase.recorded", "purchase", str(row.pk), after={"total": total}
        )
    return row


def create_employee(actor: Actor, **data) -> Employee:
    try:
        with transaction.atomic():
            emp = Employee.objects.create(**data)
            audit.record(
                "accounting.employee.created", "employee", str(emp.pk), after={"code": emp.code}
            )
    except IntegrityError:
        raise ApiError("EMPLOYEE_CODE_EXISTS", 409, "Employee code already exists.") from None
    return emp


def update_employee(actor: Actor, emp: Employee, version: int, changes: dict) -> Employee:
    before = {k: getattr(emp, k) for k in changes}
    for k, v in changes.items():
        setattr(emp, k, v)
    with transaction.atomic():
        try:
            emp.save_with_version(version)
        except StaleVersion:
            raise
        audit.record(
            "accounting.employee.updated", "employee", str(emp.pk), before=before, after=changes
        )
    return emp


def run_payroll(actor: Actor, month: date, deductions: dict | None = None) -> PayrollRun:
    """One run per month: a salary record per active employee, posted Dr salaries, Cr payable."""
    month = month.replace(day=1)
    deductions = deductions or {}
    with transaction.atomic():
        if PayrollRun.objects.select_for_update().filter(month=month).exists():
            raise ApiError("PAYROLL_ALREADY_RUN", 409, "Payroll for this month was already run.")
        staff = list(Employee.objects.filter(active=True))
        if not staff:
            raise ApiError("NO_EMPLOYEES", 409, "No active employees to pay.")
        rows = []
        for emp in staff:
            ded = Decimal(str(deductions.get(str(emp.pk), "0")))
            if ded < 0 or ded > emp.monthly_salary:
                raise ApiError("INVALID_DEDUCTION", 400, f"Invalid deduction for {emp.code}.")
            rows.append((emp, emp.monthly_salary, ded))
        gross = sum((g for _, g, _ in rows), ZERO)
        ded_total = sum((d for _, _, d in rows), ZERO)
        net = gross - ded_total
        if gross <= 0:
            raise ApiError("NO_EMPLOYEES", 409, "Total salary is zero.")
        lines = [(SALARY_EXPENSE, gross, ZERO)]
        lines.append((SALARIES_PAYABLE, ZERO, net)) if net > 0 else None
        lines.append((DEDUCTIONS_PAYABLE, ZERO, ded_total)) if ded_total > 0 else None
        entry = post_entry(
            lines, f"Payroll {month:%Y-%m}", f"payroll:{month}", month, actor.user_id
        )
        run = PayrollRun.objects.create(
            month=month,
            gross_total=gross,
            deductions_total=ded_total,
            net_total=net,
            entry=entry,
            actor_id=actor.user_id,
        )
        SalaryRecord.objects.bulk_create(
            SalaryRecord(run=run, employee=e, gross=g, deductions=d, net=g - d) for e, g, d in rows
        )
        audit.record("accounting.payroll.run", "payroll_run", str(run.pk), after={"net": net})
    return run
