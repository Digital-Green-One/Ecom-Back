# ruff: noqa: E501
"""The posting rules every deployment starts with: exactly what the platform posted before rules
were configurable. (rule_key, event_type, priority, conditions, memo, description, lines) with
lines as (side, account role, amount source, tax kind, tax amount source)."""

D, C = "debit", "credit"
DEFAULT_RULES = [
    (
        "order.delivered.sale", "order.delivered", 100, {}, "Sale: order {number}",
        "Revenue on delivery: receivable against net sales and output VAT.",
        [(D, "receivable", "total", "", ""), (C, "sales_revenue", "net", "output", "vat"),
         (C, "vat_payable", "vat", "", "")],
    ),
    (
        "payment.succeeded.gateway", "payment.succeeded", 100, {},
        "Online payment: order {order_id}", "Gateway receipt settles the receivable.",
        [(D, "gateway_clearing", "total", "", ""), (C, "receivable", "total", "", "")],
    ),
    (
        "payment.refunded.wallet", "payment.refunded", 10, {"method": "wallet"},
        "Refund: order {order_id}", "Refund to the customer wallet.",
        [(D, "sales_returns", "refund_amount", "", ""), (C, "wallet_liability", "refund_amount", "", "")],
    ),
    (
        "payment.refunded.gateway", "payment.refunded", 100, {},
        "Refund: order {order_id}", "Refund back through the gateway.",
        [(D, "sales_returns", "refund_amount", "", ""), (C, "gateway_clearing", "refund_amount", "", "")],
    ),
    (
        "order.pos_paid.card", "order.pos_paid", 10, {"payment_method": "card"},
        "POS payment ({payment_method}): order {number}", "Card terminal takes the sale.",
        [(D, "card_clearing", "total", "", ""), (C, "receivable", "total", "", "")],
    ),
    (
        "order.pos_paid.cash", "order.pos_paid", 100, {},
        "POS payment ({payment_method}): order {number}", "Till takes cash.",
        [(D, "cash", "total", "", ""), (C, "receivable", "total", "", "")],
    ),
    (
        "shipment.cod_remitted.cash", "shipment.cod_remitted", 100, {},
        "COD remitted: order {order_id}", "Courier remits cash on delivery.",
        [(D, "cash", "total", "", ""), (C, "receivable", "total", "", "")],
    ),
    (
        "wallet.credited.topup", "wallet.credited", 100, {"reason": "topup"},
        "Wallet top-up", "Top-ups only: refunds are posted from payment.refunded.",
        [(D, "gateway_clearing", "wallet_amount", "", ""), (C, "wallet_liability", "wallet_amount", "", "")],
    ),
    (
        "wallet.debited.spend", "wallet.debited", 100, {"reason": "spend"},
        "Wallet spend {reference}", "Wallet spend settles the receivable (withdrawals are paid out).",
        [(D, "wallet_liability", "wallet_amount", "", ""), (C, "receivable", "wallet_amount", "", "")],
    ),
    *[
        (
            f"payout.item_paid.{purpose}", "payout.item_paid", 100, {"purpose": purpose},
            "Payout {purpose} {batch_number} {reference}", f"Cash paid out for {purpose}.",
            [(D, debit_role, "total", "", ""), (C, "cash", "total", "", "")],
        )
        for purpose, debit_role in (
            ("vendor", "payable"),
            ("employee", "salaries_payable"),
            ("customer_withdrawal", "wallet_liability"),
            ("refund", "sales_returns"),
        )
    ],
]  # fmt: skip
