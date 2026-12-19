# ruff: noqa: E501
"""Demo payouts for local development (idempotent, dev only): customer withdrawals in every state
(with their wallet holds), payout batches in draft / submitted / approved / paid / cancelled, and
an exchange-rate history. Everything goes through the payout services, so the maker-checker rule
holds (finance creates, an admin approves), wallet funds are held/captured/released, and paid
items publish `payout.item_paid`, which accounting posts. Batches are keyed by name, withdrawals
by customer + account + amount, rates by a note marker."""

import uuid
from decimal import Decimal

from apps.identity import contracts as identity
from apps.kernel.money import Money
from apps.kernel.seeding import backdated, days_ago
from apps.payouts import services
from apps.payouts.models import ExchangeRate, PayoutBatch, PayoutItem, WithdrawalRequest

BATCH_FIELDS = (
    (PayoutBatch, "created_at", "updated_at", "submitted_at", "approved_at", "completed_at"),
    (PayoutItem, "created_at", "updated_at", "paid_at"),
    (WithdrawalRequest, "created_at", "updated_at", "decided_at", "paid_at"),
)
# currency -> [(days ago, rate)]: BDT per unit, a plausible drift
RATES = {
    "USD": [(60, "121.50"), (45, "121.90"), (30, "122.30"), (14, "122.80"), (3, "123.10")],
    "EUR": [(60, "131.20"), (30, "132.40"), (7, "133.00")],
    "GBP": [(55, "153.10"), (25, "154.20"), (5, "155.00")],
    "INR": [(50, "1.46"), (20, "1.47")],
}
# (customer key, method, account name, account ref, amount, outcome, days ago)
WITHDRAWALS = (
    ("customer1", "bkash", "Demo Customer One", "01711000011", "3000", "requested", 2),
    ("c01", "nagad", "Tahmina Akter", "01711000012", "2000", "approved", 4),
    ("c03", "bank", "Nusrat Jahan", "DEMO-1001-2002-3003", "5000", "paid", 24),
    ("c07", "bkash", "Mitu Rahman", "01711000013", "4000", "failed", 17),
    ("c09", "bkash", "Sharmin Sultana", "01711000014", "1500", "rejected", 10),
    ("c02", "nagad", "Rafiq Hasan", "01711000015", "1000", "cancelled", 6),
)
REJECT_REASON = "Account holder name does not match the wallet owner."
VENDOR_ITEMS = (
    ("Chattogram Dyeing & Finishing", "bank", "DEMO-2001-3001-1", "64000", "Purchase DEMO-PO-003"),
    ("Dhaka Textile Mills Ltd", "bank", "DEMO-2001-3001-2", "142000", "Purchase DEMO-PO-005"),
)
SALARY_NET = (
    ("Shirin Akter", "55000"),
    ("Abdul Karim", "48000"),
    ("Mitali Das", "32000"),
    ("Rubel Mia", "28000"),
    ("Sumi Khatun", "26000"),
    ("Nayeem Hasan", "24000"),
    ("Salma Begum", "28500"),
)


def _item(name, method, ref, amount, purpose, reference):
    return {
        "payee_name": name,
        "method": method,
        "account_ref": ref,
        "amount": amount,
        "purpose": purpose,
        "reference": reference,
    }


def _batch(name, items, finance, admin, *, upto, age, txn=""):
    """Create a batch and take it as far as `upto` (draft|submitted|approved|paid|cancelled)."""
    if PayoutBatch.objects.filter(name=name).exists():
        return 0
    with backdated(days_ago(age), *BATCH_FIELDS):
        batch = services.create_batch(finance, name, services.validate_items(items))
        if upto in ("submitted", "approved", "paid", "cancelled"):
            services.submit_batch(finance, batch.pk)
        if upto in ("approved", "paid"):
            services.approve_batch(admin, batch.pk)
        if upto == "paid":
            services.process_batch(finance, batch.pk)
            services.mark_batch_paid(finance, batch.pk, txn)
        if upto == "cancelled":
            services.cancel_batch(finance, batch.pk, "Duplicate of an earlier batch")
    return 1


def seed_payouts(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(("batches", "withdrawals", "exchange_rates"), 0)
    finance = identity.get_actor(actors["finance"])
    admin = identity.get_actor(actors["admin"])

    for currency, history in RATES.items():
        for age, rate in history:
            note = f"demo-seed:{currency}:{age}"
            if not ExchangeRate.objects.filter(source_note=note).exists():
                services.set_exchange_rate(
                    finance, currency, Decimal(rate), days_ago(age), note, confirm_large_change=True
                )
                made["exchange_rates"] += 1

    # withdrawals: the wallet holds the funds from the request until paid / failed / rejected
    by_outcome: dict[str, WithdrawalRequest] = {}
    for key, method, holder, ref, amount, outcome, age in WITHDRAWALS:
        existing = WithdrawalRequest.objects.filter(
            user_id=actors[key], account_ref=ref, amount=Decimal(amount)
        ).first()
        if existing is not None:
            by_outcome[outcome] = existing
            continue
        customer = identity.get_actor(actors[key])
        with backdated(days_ago(age), *BATCH_FIELDS):
            wd = services.request_withdrawal(customer, Money.of(amount), method, holder, ref)
            by_outcome[outcome] = wd
            if outcome == "rejected":
                services.reject_withdrawal(finance, wd.pk, REJECT_REASON)
            elif outcome == "cancelled":
                services.cancel_own_withdrawal(customer, wd.pk)
        made["withdrawals"] += 1

    # a draft batch holds the approved withdrawal; a processed batch pays one and fails another
    if (
        by_outcome["approved"].status == "requested"
        and not PayoutBatch.objects.filter(name="Withdrawals: next run").exists()
    ):
        with backdated(days_ago(4), *BATCH_FIELDS):
            services.approve_withdrawal(
                finance, by_outcome["approved"].pk, batch_name="Withdrawals: next run"
            )
            made["batches"] += 1
    if not PayoutBatch.objects.filter(name="Withdrawals: settled").exists():
        paid, failed = by_outcome["paid"], by_outcome["failed"]
        with backdated(days_ago(17), *BATCH_FIELDS):
            services.approve_withdrawal(finance, paid.pk, batch_name="Withdrawals: settled")
            batch = PayoutBatch.objects.get(name="Withdrawals: settled")
            services.approve_withdrawal(finance, failed.pk, batch_id=batch.pk)
            services.submit_batch(finance, batch.pk)
            services.approve_batch(admin, batch.pk)
            services.process_batch(finance, batch.pk)
            items = {i.withdrawal_id: i for i in PayoutItem.objects.filter(batch=batch)}
            services.mark_item_paid(finance, items[paid.pk].pk, "DEMO-TXN-WD-0001")
            services.mark_item_failed(finance, items[failed.pk].pk, "Mobile account is inactive")
        made["batches"] += 1

    vendors = [_item(n, m, r, a, "vendor", ref) for n, m, r, a, ref in VENDOR_ITEMS]
    salaries = [
        _item(n, "bank", f"DEMO-5001-60{i:02d}", a, "employee", "Salary")
        for i, (n, a) in enumerate(SALARY_NET, start=1)
    ]
    refund = [_item("Tahmina Akter", "bkash", "01711000012", "1850", "refund", "Order refund")]
    made["batches"] += _batch(
        "Vendor payments: first run",
        vendors[:1],
        finance,
        admin,
        upto="paid",
        age=30,
        txn="DEMO-TXN-V-0001",
    )
    made["batches"] += _batch(
        "Salaries: two months ago",
        salaries,
        finance,
        admin,
        upto="paid",
        age=28,
        txn="DEMO-TXN-S-0001",
    )
    made["batches"] += _batch(
        "Vendor payments: this month", vendors[1:], finance, admin, upto="approved", age=5
    )
    made["batches"] += _batch("Refund payouts", refund, finance, admin, upto="submitted", age=3)
    made["batches"] += _batch("Salaries: last month", salaries, finance, admin, upto="draft", age=2)
    made["batches"] += _batch(
        "Duplicate vendor batch", vendors[:1], finance, admin, upto="cancelled", age=9
    )
    return made
