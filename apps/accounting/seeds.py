"""Demo bookkeeping for local development (idempotent, dev only).

Everything goes through the accounting services, so every posting is a balanced journal entry
(trial balance, P&L and daily cash show real numbers). Sales, receipts and refunds are NOT seeded
here: they come from the ordering/payment/wallet events the other seeders produce, which the
accounting handlers post. Each row has a deterministic key (account code, vendor name, reference,
employee code, payroll month, journal source key), so a re-run creates nothing.
"""

import uuid
from decimal import Decimal

from apps.accounting import periods, services
from apps.accounting.models import (
    Account,
    Employee,
    Expense,
    JournalEntry,
    PayrollRun,
    Purchase,
    Vendor,
)
from apps.identity import contracts as identity
from apps.kernel.actor import Actor
from apps.kernel.seeding import days_ago

EXTRA_ACCOUNTS = (
    ("5400", "Courier and packaging", "expense"),
    ("5500", "Bank and gateway fees", "expense"),
)
VENDORS = (
    ("Dhaka Textile Mills Ltd", "01000-000101", "demo-sales@dtm.example.test"),
    ("Tangail Weavers Cooperative", "01000-000102", "demo-orders@tangail.example.test"),
    ("Chattogram Dyeing & Finishing", "01000-000103", "demo-accounts@ctgdye.example.test"),
    ("Narayanganj Thread House", "01000-000104", ""),
    ("Pack & Ship Supplies", "01000-000105", "demo-hello@packship.example.test"),
    ("Old Town Embroidery Studio", "01000-000106", "demo-studio@oldtown.example.test"),
)
EMPLOYEES = (
    ("EMP-001", "Shirin Akter", "Store manager", "55000", "manager2"),
    ("EMP-002", "Abdul Karim", "Accountant", "48000", "finance2"),
    ("EMP-003", "Mitali Das", "Customer support", "32000", "support2"),
    ("EMP-004", "Rubel Mia", "Warehouse keeper", "28000", "warehouse2"),
    ("EMP-005", "Sumi Khatun", "Cashier (Chattogram)", "26000", "cashier2"),
    ("EMP-006", "Nayeem Hasan", "Cashier (pop-up)", "24000", "cashier3"),
    ("EMP-007", "Salma Begum", "Tailor", "30000", None),
)
# (vendor index, days ago, total, reference, paid)
PURCHASES = (
    (0, 58, "180000", "DEMO-PO-001", True),
    (1, 52, "126000", "DEMO-PO-002", True),
    (2, 44, "64000", "DEMO-PO-003", False),
    (3, 37, "18500", "DEMO-PO-004", True),
    (0, 29, "142000", "DEMO-PO-005", False),
    (1, 21, "98000", "DEMO-PO-006", True),
    (5, 13, "47500", "DEMO-PO-007", False),
    (2, 6, "72000", "DEMO-PO-008", False),
)
# (account, days ago, amount, vendor index or None, memo)
EXPENSES = (
    ("5200", 57, "35000", None, "Shop rent: month 1"),
    ("5200", 27, "35000", None, "Shop rent: month 2"),
    ("5200", 54, "6200", None, "Electricity and internet"),
    ("5200", 24, "6850", None, "Electricity and internet"),
    ("5300", 50, "15000", None, "Facebook and Instagram ads"),
    ("5300", 31, "22000", None, "Eid campaign ads"),
    ("5300", 9, "12000", None, "Influencer collaboration"),
    ("5400", 46, "4200", 4, "Packaging boxes and tissue"),
    ("5400", 33, "3600", 4, "Courier bags"),
    ("5400", 15, "5100", 4, "Packaging boxes and tissue"),
    ("5500", 40, "2150", None, "Gateway fees"),
    ("5500", 12, "2780", None, "Gateway fees"),
    ("5900", 35, "1800", None, "Office supplies"),
    ("5900", 19, "7500", None, "Shop signage repair"),
    ("5900", 4, "2400", None, "Cleaning service"),
)


def _actor(actors: dict[str, uuid.UUID], key: str) -> Actor:
    return identity.get_actor(actors[key])


def seed_accounting(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(
        (
            "accounts",
            "fiscal_years",
            "vendors",
            "employees",
            "purchases",
            "expenses",
            "payroll_runs",
            "journals",
        ),
        0,
    )
    finance = _actor(actors, "finance")
    made["fiscal_years"] = periods.ensure_fiscal_years(
        finance, days_ago(400).date(), days_ago(-30).date()
    )
    for code, name, kind in EXTRA_ACCOUNTS:
        if not Account.objects.filter(code=code).exists():
            services.create_account(finance, code, name, kind)
            made["accounts"] += 1

    vendors = []
    for name, phone, email in VENDORS:
        vendor = Vendor.objects.filter(name=name).first()
        if vendor is None:
            vendor = services.create_vendor(finance, name=name, phone=phone, email=email)
            made["vendors"] += 1
        vendors.append(vendor)

    for code, name, position, salary, key in EMPLOYEES:
        if not Employee.objects.filter(code=code).exists():
            services.create_employee(
                finance,
                code=code,
                name=name,
                position=position,
                monthly_salary=Decimal(salary),
                user_id=actors.get(key) if key else None,
                joined_on=days_ago(300).date(),
            )
            made["employees"] += 1

    # opening balances: owner's capital in cash, opening stock at cost
    for key, memo, debit, amount in (
        ("demo-capital", "Owner capital injected", services.CASH, "1600000"),
        ("demo-opening-stock", "Opening stock at cost", services.INVENTORY, "350000"),
    ):
        if not JournalEntry.objects.filter(source_key=f"manual:{key}").exists():
            services.post_manual(
                finance,
                [(debit, Decimal(amount), 0), ("3000", 0, Decimal(amount))],
                memo,
                days_ago(61).date(),
                key,
            )
            made["journals"] += 1

    for vendor_i, days, total, reference, paid in PURCHASES:
        if not Purchase.objects.filter(reference=reference).exists():
            services.record_purchase(
                finance,
                vendors[vendor_i].pk,
                days_ago(days).date(),
                Decimal(total),
                reference,
                paid,
                "VAT15-IN" if vendor_i in (0, 2) else None,  # some suppliers charge input VAT
            )
            made["purchases"] += 1

    for account, days, amount, vendor_i, memo in EXPENSES:
        spent_on = days_ago(days).date()
        if not Expense.objects.filter(account__code=account, memo=memo, amount=amount).exists():
            services.record_expense(
                finance,
                spent_on,
                account,
                Decimal(amount),
                vendors[vendor_i].pk if vendor_i is not None else None,
                memo,
                "VAT15-IN" if account in ("5200", "5400") else None,
            )
            made["expenses"] += 1

    # payroll for the two previous full months (a small deduction for the tailor)
    for back in (2, 1):
        month = days_ago(30 * back).date().replace(day=1)
        if not PayrollRun.objects.filter(month=month).exists():
            tailor = Employee.objects.get(code="EMP-007")
            services.run_payroll(finance, month, {str(tailor.pk): "1500"})
            made["payroll_runs"] += 1

    # a manual correction that is posted and then reversed
    if not JournalEntry.objects.filter(source_key="manual:demo-accrual").exists():
        entry = services.post_manual(
            finance,
            [("5300", Decimal("9000"), 0), (services.PAYABLE, 0, Decimal("9000"))],
            "Accrued ad spend (booked twice, reversed)",
            days_ago(8).date(),
            "demo-accrual",
        )
        services.reverse_entry(
            _actor(actors, "admin"), entry.pk, "Duplicate booking", days_ago(7).date()
        )
        made["journals"] += 2
    return made
