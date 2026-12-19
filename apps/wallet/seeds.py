"""Demo wallet activity for local development (idempotent, dev only): top-up requests that are
approved, pending, rejected and cancelled, plus staff adjustments. Every credit goes through the
wallet services (ledger entry, projection, outbox event, so accounting posts the liability).
Payment references (`DEMO-...`) and adjustment keys are the idempotency markers. Ledger rows are
append-only, so statements show the real (recent) time; requests and events are back-dated."""

import uuid

from apps.identity import contracts as identity
from apps.kernel.money import Money
from apps.kernel.seeding import backdated, days_ago
from apps.wallet import services
from apps.wallet.models import LedgerEntry, TopUpRequest

SLIP = "https://picsum.photos/seed/{key}/600/800"
# (customer key, method, reference, amount, outcome, days ago, note)
TOPUPS = (
    ("customer1", "bkash", "DEMO-BK-0001", "20000", "approved", 59, "Eid shopping fund"),
    ("c01", "bkash", "DEMO-BK-0002", "10000", "approved", 57, ""),
    ("c02", "nagad", "DEMO-NG-0003", "8000", "approved", 50, ""),
    ("c03", "bank", "DEMO-BANK-0004", "25000", "approved", 45, "Bank transfer from salary account"),
    ("c05", "bkash", "DEMO-BK-0005", "6000", "approved", 40, ""),
    ("c07", "bkash", "DEMO-BK-0006", "15000", "approved", 35, ""),
    ("customer2", "nagad", "DEMO-NG-0007", "5000", "approved", 30, ""),
    ("c09", "bkash", "DEMO-BK-0008", "12000", "approved", 25, ""),
    ("c11", "rocket", "DEMO-RK-0009", "7000", "approved", 20, ""),
    ("c04", "bkash", "DEMO-BK-0010", "3000", "pending", 2, "Please approve, slip attached"),
    ("c06", "nagad", "DEMO-NG-0011", "4500", "pending", 1, ""),
    ("c13", "bank", "DEMO-BANK-0012", "10000", "pending", 3, "Cash deposit at branch"),
    ("c08", "bkash", "DEMO-BK-9001", "2000", "rejected", 15, ""),
    ("c10", "nagad", "DEMO-NG-9002", "2500", "rejected", 9, ""),
    ("c12", "bkash", "DEMO-BK-9003", "1500", "cancelled", 12, "Sent to wrong number, cancelling"),
)
REJECT_REASON = {
    "DEMO-BK-9001": "Transaction ID not found in our bKash statement.",
    "DEMO-NG-9002": "Amount received does not match the amount requested.",
}
# (customer key, kind, amount, key, reason, days ago)
ADJUSTMENTS = (
    ("c02", "credit", "500", "demo-goodwill-1", "Goodwill credit for a late delivery", 22),
    ("c01", "credit", "250", "demo-promo-2", "Referral bonus", 18),
    ("c05", "debit", "200", "demo-fix-3", "Correction: bonus credited twice", 11),
)


def seed_wallet(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(("topups", "adjustments"), 0)
    staff = identity.get_actor(actors["finance"])
    for key, method, reference, amount, outcome, age, note in TOPUPS:
        if TopUpRequest.objects.filter(method=method, reference=reference).exists():
            continue
        customer = identity.get_actor(actors[key])
        when = days_ago(age)
        with backdated(when, (TopUpRequest, "created_at", "updated_at")):
            row = services.submit_topup(
                customer,
                Money.of(amount),
                method,
                reference,
                proof_url=SLIP.format(key=reference.lower()),
                note=note,
            )
        if outcome == "cancelled":
            services.cancel_topup(customer, row.pk)
        elif outcome != "pending":
            decided = days_ago(max(age - 1, 0), hour=15)
            with backdated(decided, (TopUpRequest, "updated_at")):
                if outcome == "approved":
                    services.approve_topup(staff, row.pk, None, note="Verified against statement")
                else:
                    services.reject_topup(staff, row.pk, REJECT_REASON[reference])
            TopUpRequest.objects.filter(pk=row.pk).update(decided_at=decided, updated_at=decided)
        made["topups"] += 1

    for key, kind, amount, idem, reason, age in ADJUSTMENTS:
        if LedgerEntry.objects.filter(idempotency_key=f"adjust:{idem}").exists():
            continue
        with backdated(days_ago(age)):
            services.adjust(staff, actors[key], kind, Money.of(amount), reason, idem)
        made["adjustments"] += 1
    return made
