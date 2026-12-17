"""Read-only report builders. Data comes ONLY from other modules' contracts (no tables of ours,
no raw SQL). Every report returns `{"columns": [...], "rows": [dict, ...]}`; money and ratios are
strings (2 dp) so JSON and CSV agree. Results are cached for REPORT_CACHE_TTL seconds."""

import csv
import io
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.utils import timezone

from apps.catalog import contracts as catalog
from apps.fulfillment import contracts as fulfillment
from apps.inventory import contracts as inventory
from apps.kernel.errors import ApiError
from apps.ordering import contracts as ordering
from apps.payments import contracts as payments
from apps.wallet import contracts as wallet

REPORT_CACHE_TTL = 60
MAX_RANGE_DAYS = 366
DEFAULT_DAYS = 30
CENT = Decimal("0.01")


def _m(value) -> str:
    return str((Decimal(value or 0)).quantize(CENT))


def resolve_range(start: date | None, end: date | None) -> tuple[date, date]:
    end = end or timezone.now().date()
    start = start or end - timedelta(days=DEFAULT_DAYS - 1)
    if start > end:
        raise ApiError("INVALID_FILTER", 400, "start must not be after end.")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise ApiError("INVALID_FILTER", 400, f"Range is limited to {MAX_RANGE_DAYS} days.")
    return start, end


def _sales_by_day(start, end, **_):
    rows = [
        {"day": r["day"].isoformat(), "orders": r["orders"], "revenue": _m(r["revenue"])}
        for r in ordering.sales_by_day(start, end)
    ]
    return ["day", "orders", "revenue"], rows


def _sales_by_product(start, end, limit, **_):
    rows = [
        {
            "product_id": str(r["product_id"]),
            "product": r["product_name"],
            "qty": r["qty"],
            "revenue": _m(r["revenue"]),
        }
        for r in ordering.sales_by_product(start, end, limit)
    ]
    return ["product_id", "product", "qty", "revenue"], rows


def _sales_by_category(start, end, **_):
    lines = ordering.sales_by_product(start, end, 10_000)
    cats = catalog.categories_for_products([r["product_id"] for r in lines])
    totals: dict[str, list] = defaultdict(lambda: [0, Decimal(0)])
    for r in lines:
        name = cats.get(r["product_id"], (None, "Unknown"))[1]
        totals[name][0] += r["qty"]
        totals[name][1] += r["revenue"]
    rows = [
        {"category": name, "qty": qty, "revenue": _m(rev)}
        for name, (qty, rev) in sorted(totals.items(), key=lambda kv: (-kv[1][1], kv[0]))
    ]
    return ["category", "qty", "revenue"], rows


def _orders_by_status(start, end, **_):
    counts = ordering.orders_by_status(start, end)
    return ["status", "orders"], [{"status": s, "orders": n} for s, n in sorted(counts.items())]


def _stock_rows():
    levels = inventory.stock_by_variant()
    prices = catalog.get_current_prices(levels.keys())
    snaps = catalog.get_variants(levels.keys())
    return levels, prices, snaps


def _stock_value(**_):
    """Retail value (current list price x available) of sellable stock, by product."""
    levels, prices, snaps = _stock_rows()
    per: dict[str, list] = defaultdict(lambda: [0, Decimal(0)])
    for vid, (on_hand, _reserved) in levels.items():
        snap, price = snaps.get(vid), prices.get(vid)
        if snap is None or price is None:
            continue
        per[snap.product_name][0] += on_hand
        per[snap.product_name][1] += price.amount * on_hand
    rows = [
        {"product": name, "on_hand": qty, "value": _m(value)}
        for name, (qty, value) in sorted(per.items(), key=lambda kv: (-kv[1][1], kv[0]))
    ]
    total = sum((v for _, v in per.values()), Decimal(0))
    rows.append(
        {"product": "TOTAL", "on_hand": sum(q for q, _ in per.values()), "value": _m(total)}
    )
    return ["product", "on_hand", "value"], rows


def _low_stock(threshold, **_):
    levels, _prices, snaps = _stock_rows()
    rows = []
    for vid, (on_hand, reserved) in levels.items():
        available = on_hand - reserved
        snap = snaps.get(vid)
        if snap is not None and snap.is_active and available <= threshold:
            rows.append(
                {
                    "sku": snap.sku,
                    "product": snap.product_name,
                    "on_hand": on_hand,
                    "reserved": reserved,
                    "available": available,
                }
            )
    rows.sort(key=lambda r: (r["available"], r["sku"]))
    return ["sku", "product", "on_hand", "reserved", "available"], rows


def _payments_summary(start, end, **_):
    rows = [
        {
            "gateway": r["gateway"] or "none",
            "status": r["status"],
            "payments": r["n"],
            "amount": _m(r["amount"]),
            "refunded": _m(r["refunded"]),
        }
        for r in payments.payments_summary(start, end)
    ]
    return ["gateway", "status", "payments", "amount", "refunded"], rows


def _wallet_liability(**_):
    w = wallet.liability_summary()
    row = {"wallets": w["wallets"], "balance": _m(w["balance"]), "held": _m(w["held"])}
    return ["wallets", "balance", "held"], [row]


def _cod_outstanding(**_):
    c = fulfillment.cod_outstanding()
    row = {
        "shipments": c["shipments"],
        "cod_total": _m(c["cod_total"]),
        "awaiting_collection": _m(c["awaiting_collection"]),
        "awaiting_remittance": _m(c["awaiting_remittance"]),
        "remitted": _m(c["remitted"]),
    }
    return list(row), [row]


REPORTS = {
    "sales-by-day": _sales_by_day,
    "sales-by-product": _sales_by_product,
    "sales-by-category": _sales_by_category,
    "orders-by-status": _orders_by_status,
    "stock-value": _stock_value,
    "low-stock": _low_stock,
    "payments-summary": _payments_summary,
    "wallet-liability": _wallet_liability,
    "cod-outstanding": _cod_outstanding,
}


def run(
    name: str,
    start: date | None = None,
    end: date | None = None,
    limit: int = 20,
    threshold: int = 5,
) -> dict:
    builder = REPORTS.get(name)
    if builder is None:
        raise ApiError("REPORT_NOT_FOUND", 404, "Unknown report.")
    start, end = resolve_range(start, end)
    key = f"report:{name}:{start}:{end}:{limit}:{threshold}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    columns, rows = builder(start=start, end=end, limit=limit, threshold=threshold)
    result = {
        "name": name,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "columns": columns,
        "rows": rows,
    }
    cache.set(key, result, REPORT_CACHE_TTL)
    return result


def dashboard(start: date | None = None, end: date | None = None) -> dict:
    keys = ("sales-by-day", "orders-by-status", "payments-summary", "wallet-liability")
    out = {k: run(k, start, end) for k in (*keys, "cod-outstanding")}
    low = run("low-stock")
    return {
        "reports": {k: v["rows"] for k, v in out.items()},
        "low_stock_count": len(low["rows"]),
    }


def to_csv(result: dict) -> str:
    """CSV with formula-injection neutralised (cells starting with = + - @ get a leading quote)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(result["columns"])
    for row in result["rows"]:
        cells = []
        for c in result["columns"]:
            v = str(row.get(c, ""))
            cells.append(
                "'" + v if v[:1] in ("=", "+", "@") or (v[:1] == "-" and not _num(v)) else v
            )
        writer.writerow(cells)
    return buf.getvalue()


def _num(v: str) -> bool:
    try:
        Decimal(v)
        return True
    except ArithmeticError:
        return False
