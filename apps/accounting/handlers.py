"""Auto-postings from outbox events. Each handler hands its event to the rule engine
(`rules.post_event`), which loads the active posting rule, builds the lines and posts with
`source_key = event:<id>`, so a redelivered event is a no-op on top of the inbox's own
exactly-once guarantee. What a rule posts is data (see `default_rules.py` for the defaults): revenue
is recognised on delivery (Dr receivable, Cr net sales and output VAT); cash arrives as gateway
receipts or remitted COD (Cr receivable), wallet spend settles receivable from the wallet liability,
and refunds are contra-revenue (Dr sales returns). A missing rule raises POSTING_RULE_MISSING, which
the inbox records and retries; it is never skipped silently. An event whose rules exist but none
matches (a wallet credit that is a refund) is intentionally not posted.
"""

from apps.accounting import rules
from apps.kernel.events import EventEnvelope, subscribe

CONSUMER = "accounting"


@subscribe("order.delivered", 1, CONSUMER)
def order_delivered(event: EventEnvelope) -> None:
    rules.post_event(event)


@subscribe("payment.succeeded", 1, CONSUMER)
def payment_captured(event: EventEnvelope) -> None:
    rules.post_event(event)


@subscribe("payment.refunded", 1, CONSUMER)
def payment_refunded(event: EventEnvelope) -> None:
    rules.post_event(event)


@subscribe("order.pos_paid", 1, CONSUMER)
def pos_paid(event: EventEnvelope) -> None:
    """Counter sale: the till takes the money at once (cash, or the card terminal's clearing
    account), settling the receivable that `order.delivered` opened for the same sale."""
    rules.post_event(event)


@subscribe("shipment.cod_remitted", 1, CONSUMER)
def cod_remitted(event: EventEnvelope) -> None:
    rules.post_event(event)


@subscribe("wallet.credited", 1, CONSUMER)
def wallet_credited(event: EventEnvelope) -> None:
    rules.post_event(event)  # top-ups only; refunds are posted from payment.refunded


@subscribe("wallet.debited", 1, CONSUMER)
def wallet_spent(event: EventEnvelope) -> None:
    rules.post_event(event)  # spend only; a withdrawal is posted by its payout


@subscribe("payout.item_paid", 1, CONSUMER)
def payout_paid(event: EventEnvelope) -> None:
    """Finance pays out through a bank or mobile-money portal: cash leaves, and the matching
    liability or contra-revenue is cleared (an unknown purpose is POSTING_RULE_MISSING)."""
    rules.post_event(event)
