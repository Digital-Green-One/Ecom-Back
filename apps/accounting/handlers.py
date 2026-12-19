"""Auto-postings from outbox events. Each handler posts with `source_key = <event type>:<id>`, so
a redelivered event is a no-op on top of the inbox's own exactly-once guarantee.

Chart (see the seed migration): revenue is recognised on delivery (Dr receivable, Cr sales); cash
arrives as gateway receipts or remitted COD (Cr receivable), wallet spend settles receivable from
the wallet liability, and refunds are contra-revenue (Dr sales returns).
"""

from decimal import Decimal

from apps.accounting import chart, tax
from apps.accounting import services as s
from apps.kernel.events import EventEnvelope, subscribe

ZERO = Decimal("0.00")
CONSUMER = "accounting"


def _post(
    event: EventEnvelope, debit: str, credit: str, amount, memo: str, suffix: str = ""
) -> None:
    amount = Decimal(str(amount))
    if amount <= 0:
        return
    s.post_entry(
        [(debit, amount, ZERO), (credit, ZERO, amount)],
        memo,
        f"event:{event.id}{suffix}",
        event.occurred_at.date(),
        shift_if_closed=True,
    )


@subscribe("order.delivered", 1, CONSUMER)
def order_delivered(event: EventEnvelope) -> None:
    """Dr receivable (gross); Cr sales (net) and output VAT when the order snapshotted VAT."""
    p = event.payload
    total = Decimal(str(p["grand_total"]))
    vat = Decimal(str(p.get("vat_total") or 0))
    if total <= 0:
        return
    day = event.occurred_at.date()
    code = tax.active_code("output", day) if vat > 0 else None
    lines = [(s.RECEIVABLE, total, ZERO)]
    if vat > 0 and total - vat > 0:
        sales = (s.SALES, ZERO, total - vat, code, vat) if code else (s.SALES, ZERO, total - vat)
        vat_acct = (
            tax.vat_account(code).code if code else chart.account_for_role("vat_payable").code
        )
        lines += [sales, (vat_acct, ZERO, vat)]
    else:
        lines.append((s.SALES, ZERO, total))
    s.post_entry(
        lines, f"Sale: order {p['number']}", f"event:{event.id}", day, shift_if_closed=True
    )


@subscribe("payment.succeeded", 1, CONSUMER)
def payment_captured(event: EventEnvelope) -> None:
    p = event.payload
    _post(event, s.GATEWAY, s.RECEIVABLE, p["amount"], f"Online payment: order {p['order_id']}")


@subscribe("payment.refunded", 1, CONSUMER)
def payment_refunded(event: EventEnvelope) -> None:
    p = event.payload
    credit = s.WALLET_LIABILITY if p.get("method") == "wallet" else s.GATEWAY
    _post(event, s.SALES_RETURNS, credit, p["refund_amount"], f"Refund: order {p['order_id']}")


@subscribe("order.pos_paid", 1, CONSUMER)
def pos_paid(event: EventEnvelope) -> None:
    """Counter sale: the till takes the money at once (cash on hand, or the card terminal's
    clearing account), settling the receivable that `order.delivered` opened for the same sale."""
    p = event.payload
    debit = s.GATEWAY if p.get("payment_method") == "card" else s.CASH
    _post(
        event,
        debit,
        s.RECEIVABLE,
        p["amount"],
        f"POS payment ({p['payment_method']}): order {p['number']}",
    )


@subscribe("shipment.cod_remitted", 1, CONSUMER)
def cod_remitted(event: EventEnvelope) -> None:
    p = event.payload
    _post(event, s.CASH, s.RECEIVABLE, p["amount"], f"COD remitted: order {p['order_id']}")


@subscribe("wallet.credited", 1, CONSUMER)
def wallet_credited(event: EventEnvelope) -> None:
    p = event.payload
    if p["reason"] == "topup":  # refunds are posted from payment.refunded
        _post(event, s.GATEWAY, s.WALLET_LIABILITY, p["amount"], "Wallet top-up")


@subscribe("wallet.debited", 1, CONSUMER)
def wallet_spent(event: EventEnvelope) -> None:
    p = event.payload
    if p["reason"] == "spend":
        _post(
            event, s.WALLET_LIABILITY, s.RECEIVABLE, p["amount"], f"Wallet spend {p['reference']}"
        )


# Payouts (finance pays out through a bank or mobile-money portal): cash leaves, and the matching
# liability or contra-revenue is cleared. A customer withdrawal clears the wallet liability here;
# the wallet's own `wallet.debited` (reason "withdrawal") is deliberately not posted above.
PAYOUT_DEBIT = {
    "vendor": s.PAYABLE,
    "employee": s.SALARIES_PAYABLE,
    "customer_withdrawal": s.WALLET_LIABILITY,
    "refund": s.SALES_RETURNS,
}


@subscribe("payout.item_paid", 1, CONSUMER)
def payout_paid(event: EventEnvelope) -> None:
    p = event.payload
    _post(
        event,
        PAYOUT_DEBIT[p["purpose"]],
        s.CASH,
        p["amount"],
        f"Payout {p['purpose']} {p['batch_number']} {p.get('reference', '')}".strip(),
    )
