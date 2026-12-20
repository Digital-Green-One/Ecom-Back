"""Product performance: per variant sold, revenue, cost, profit, stock, price and cost history.

Built from contracts only. Sold = delivered orders (a returned order leaves "delivered", so it
drops out). Profit is computed over the lines whose cost was known when they were delivered;
`cost_unknown_qty` says how many sold units are missing from that. Constant number of queries:
the grouped sales numbers come from two queries however many variants the product has.
"""

import uuid
from datetime import date
from decimal import Decimal

from apps.catalog import contracts as catalog
from apps.inventory import contracts as inventory
from apps.ordering import contracts as ordering

CENT = Decimal("0.01")
ZERO = Decimal(0)


def _m(value) -> str:
    return str(Decimal(value or 0).quantize(CENT))


def _opt(value) -> str | None:
    return None if value is None else _m(value)


def _label(snap) -> str:
    parts = [p for p in (snap.color, snap.size) if p]
    return " / ".join(parts + [snap.sku]) if parts else snap.sku


def product_performance(product_id: uuid.UUID, start: date | None, end: date | None) -> dict:
    snaps = catalog.product_variants(product_id)  # 404 PRODUCT_NOT_FOUND
    ids = [s.variant_id for s in snaps]
    sales = ordering.product_sales(product_id, start, end)
    costs = inventory.cost_for_sale(ids)
    stock = inventory.stock_by_variant(variant_ids=ids)
    prices = catalog.price_histories(ids)
    history = inventory.cost_history(ids)
    by_price: dict[uuid.UUID, list] = {}
    for row in sales["by_price"]:
        by_price.setdefault(row["variant_id"], []).append(
            {"unit_price": _m(row["unit_price"]), "qty": row["sold_qty"]}
        )

    variants, tot = [], dict(qty=0, revenue=ZERO, known_rev=ZERO, known_cost=ZERO, unknown=0)
    for snap in snaps:
        row = sales["by_variant"].get(snap.variant_id)
        qty = row["sold_qty"] if row else 0
        revenue = row["revenue"] or ZERO if row else ZERO
        known_qty = (row["known_qty"] or 0) if row else 0
        known_rev = (row["known_revenue"] or ZERO) if row else ZERO
        known_cost = (row["known_cost"] or ZERO) if row else ZERO
        unknown = qty - known_qty
        tot["qty"] += qty
        tot["revenue"] += revenue
        tot["known_rev"] += known_rev
        tot["known_cost"] += known_cost
        tot["unknown"] += unknown
        variants.append(
            {
                "variant_id": snap.variant_id,
                "label": _label(snap),
                "sku": snap.sku,
                "sold_qty": qty,
                "revenue": _m(revenue),
                "avg_selling_price": _opt(revenue / qty) if qty else None,
                "avg_cost": _opt(costs.get(snap.variant_id)),
                "sold_avg_cost": _opt(known_cost / known_qty) if known_qty else None,
                "profit": _opt(known_rev - known_cost) if known_qty else None,
                "cost_unknown_qty": unknown,
                "stock_left": stock.get(snap.variant_id, (0, 0))[0],
                "price_history": [
                    {"effective_from": at, "amount": _m(amount)}
                    for at, amount in prices.get(snap.variant_id, [])
                ],
                "sales_by_price": by_price.get(snap.variant_id, []),
            }
        )
    label = {s.variant_id: _label(s) for s in snaps}
    return {
        "product_id": product_id,
        "product_name": snaps[0].product_name if snaps else "",
        "start": start,
        "end": end,
        "variants": variants,
        "totals": {
            "sold_qty": tot["qty"],
            "revenue": _m(tot["revenue"]),
            "profit": _m(tot["known_rev"] - tot["known_cost"]),
            "cost_unknown_qty": tot["unknown"],
            "stock_left": sum(v["stock_left"] for v in variants),
        },
        "cost_history": [
            {
                "date": h["created_at"],
                "variant_id": h["variant_id"],
                "label": label.get(h["variant_id"], ""),
                "qty": h["qty"],
                "unit_cost": _m(h["unit_cost"]),
                "avg_cost_after": _opt(h["avg_cost_after"]),
                "note": h["reason"],
                "actor_id": h["actor_id"],
            }
            for h in history
        ],
    }
