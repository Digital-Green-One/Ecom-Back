"""The ONLY data the assistant's SQL can read: curated, read-only views defined here in code.

Rules for a view: no personal data (no names, emails, phones, addresses, tokens, hashes), no
free-text columns that customers or staff type, aggregate where individual rows are not needed.
Add a view by appending a `DataView` to VIEWS (see docs/ops.md); `sync_views` (run after every
`migrate`) drops and recreates all of them, so a schema change in a source table can never leave
a stale view behind. Each view's SQL is rendered per database vendor (SQLite / PostgreSQL)."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from django.db import connection as default_connection

log = logging.getLogger(__name__)

ALL = frozenset({"admin", "manager", "finance"})
FINANCE = frozenset({"admin", "finance"})


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    note: str = ""


@dataclass(frozen=True)
class DataView:
    name: str
    summary: str
    columns: tuple[Column, ...]
    roles: frozenset[str]
    sql: Callable[[str], str]  # vendor ("sqlite" | "postgresql") -> SELECT text
    tables: tuple[str, ...] = field(default=())  # source tables, to skip if not migrated yet


def day(vendor: str, col: str) -> str:
    return f"date({col})" if vendor == "sqlite" else f"CAST({col} AS date)"


def age_days(vendor: str, col: str) -> str:
    if vendor == "sqlite":
        return f"CAST(julianday('now') - julianday({col}) AS INTEGER)"
    return f"CAST(EXTRACT(EPOCH FROM (now() - {col})) / 86400 AS INTEGER)"


def _c(*specs: str) -> tuple[Column, ...]:
    """'name:type' or 'name:type:note'."""
    return tuple(Column(*s.split(":", 2)) for s in specs)


def _orders(v: str) -> str:
    return f"""SELECT o.id AS order_id, o.number AS order_number, o.status, o.channel,
  o.payment_method, o.payment_status, o.currency, o.subtotal, o.discount_total, o.delivery_fee,
  o.vat_total, o.grand_total, o.wallet_amount, o.coupon_code, o.user_id AS customer_id,
  o.placed_at, {day(v, "o.placed_at")} AS placed_day
FROM ordering_order o"""


def _sales(v: str) -> str:
    return f"""SELECT l.id AS line_id, o.number AS order_number, o.status AS order_status,
  o.channel, o.payment_method, o.placed_at, {day(v, "o.placed_at")} AS placed_day,
  l.product_id, l.variant_id, l.sku, l.product_name, l.color, l.size, l.qty, l.unit_price,
  l.discount, l.line_total, l.vat_amount, st.name AS store_name
FROM ordering_orderline l
JOIN ordering_order o ON o.id = l.order_id
LEFT JOIN inventory_store st ON st.id = l.store_id"""


def _products(v: str) -> str:
    return """SELECT va.id AS variant_id, p.id AS product_id, p.product_code,
  p.name AS product_name, p.status AS product_status, b.name AS brand, c.name AS category,
  va.sku, va.barcode, va.color, va.size, va.is_active AS variant_active
FROM catalog_productvariant va
JOIN catalog_product p ON p.id = va.product_id
LEFT JOIN catalog_brand b ON b.id = p.brand_id
LEFT JOIN catalog_category c ON c.id = p.category_id"""


def _stock(v: str) -> str:
    return """SELECT s.name AS store_name, s.code AS store_code, va.sku, va.barcode,
  p.name AS product_name, va.color, va.size, sl.on_hand, sl.reserved,
  sl.on_hand - sl.reserved AS available
FROM inventory_stocklevel sl
JOIN inventory_store s ON s.id = sl.store_id
JOIN catalog_productvariant va ON va.id = sl.variant_id
JOIN catalog_product p ON p.id = va.product_id"""


def _payments(v: str) -> str:
    return f"""SELECT {day(v, "created_at")} AS day, gateway, status, purpose, currency,
  COUNT(*) AS payments, SUM(amount) AS amount, SUM(refunded_amount) AS refunded
FROM payments_payment
GROUP BY {day(v, "created_at")}, gateway, status, purpose, currency"""


def _wallets(v: str) -> str:
    return """SELECT currency, COUNT(*) AS wallets, SUM(balance) AS balance, SUM(held) AS held
FROM wallet_wallet
GROUP BY currency"""


def _purchases(v: str) -> str:
    return """SELECT pu.purchased_on, vd.name AS vendor, pu.reference, pu.total, pu.paid
FROM accounting_purchase pu
LEFT JOIN accounting_vendor vd ON vd.id = pu.vendor_id"""


def _cod(v: str) -> str:
    return f"""SELECT sh.order_number, sh.courier, sh.status, sh.cod_amount, sh.cod_collected,
  sh.cod_remitted, sh.cod_amount - sh.cod_collected AS uncollected,
  sh.cod_collected - sh.cod_remitted AS awaiting_remittance,
  {day(v, "sh.created_at")} AS created_day, {age_days(v, "sh.created_at")} AS age_days
FROM fulfillment_shipment sh
WHERE sh.cod_amount > 0"""


VIEWS: tuple[DataView, ...] = (
    DataView(
        "v_orders",
        "One row per order (no customer contact or address data).",
        _c(
            "order_id:id",
            "order_number:text",
            "status:text:pending|confirmed|packed|shipped|delivered|cancelled|returned",
            "channel:text:online|pos",
            "payment_method:text:cod|online|cash|card",
            "payment_status:text:unpaid|paid",
            "currency:text",
            "subtotal:number",
            "discount_total:number",
            "delivery_fee:number",
            "vat_total:number",
            "grand_total:number",
            "wallet_amount:number:part paid from wallet",
            "coupon_code:text",
            "customer_id:id:opaque id, null for guests",
            "placed_at:datetime",
            "placed_day:date",
        ),
        ALL,
        _orders,
        ("ordering_order",),
    ),
    DataView(
        "v_sales",
        "One row per order line (sold items). Filter order_status to exclude cancelled/returned.",
        _c(
            "line_id:id",
            "order_number:text",
            "order_status:text",
            "channel:text:online|pos",
            "payment_method:text",
            "placed_at:datetime",
            "placed_day:date",
            "product_id:id",
            "variant_id:id",
            "sku:text",
            "product_name:text",
            "color:text",
            "size:text",
            "qty:integer",
            "unit_price:number",
            "discount:number",
            "line_total:number",
            "vat_amount:number",
            "store_name:text",
        ),
        ALL,
        _sales,
        ("ordering_orderline", "ordering_order", "inventory_store"),
    ),
    DataView(
        "v_products",
        "One row per product variant (catalogue).",
        _c(
            "variant_id:id",
            "product_id:id",
            "product_code:text",
            "product_name:text",
            "product_status:text",
            "brand:text",
            "category:text",
            "sku:text",
            "barcode:text",
            "color:text",
            "size:text",
            "variant_active:boolean",
        ),
        ALL,
        _products,
        ("catalog_productvariant", "catalog_product", "catalog_brand", "catalog_category"),
    ),
    DataView(
        "v_stock_levels",
        "Current stock per variant per store.",
        _c(
            "store_name:text",
            "store_code:text",
            "sku:text",
            "barcode:text",
            "product_name:text",
            "color:text",
            "size:text",
            "on_hand:integer",
            "reserved:integer",
            "available:integer:on_hand - reserved",
        ),
        ALL,
        _stock,
        ("inventory_stocklevel", "inventory_store", "catalog_productvariant", "catalog_product"),
    ),
    DataView(
        "v_payments_summary",
        "Payments aggregated per day, gateway, status and purpose (finance).",
        _c(
            "day:date",
            "gateway:text",
            "status:text",
            "purpose:text:order|wallet_topup",
            "currency:text",
            "payments:integer",
            "amount:number",
            "refunded:number",
        ),
        FINANCE,
        _payments,
        ("payments_payment",),
    ),
    DataView(
        "v_wallet_balances_agg",
        "Total customer wallet balances per currency: what the business owes (finance, no "
        "per-customer rows).",
        _c("currency:text", "wallets:integer", "balance:number", "held:number"),
        FINANCE,
        _wallets,
        ("wallet_wallet",),
    ),
    DataView(
        "v_purchases",
        "Supplier purchases (finance).",
        _c(
            "purchased_on:date",
            "vendor:text",
            "reference:text",
            "total:number",
            "paid:boolean",
        ),
        FINANCE,
        _purchases,
        ("accounting_purchase", "accounting_vendor"),
    ),
    DataView(
        "v_cod_aging",
        "Cash-on-delivery shipments: collected and remitted cash, and age (finance).",
        _c(
            "order_number:text",
            "courier:text",
            "status:text:shipment status",
            "cod_amount:number",
            "cod_collected:number",
            "cod_remitted:number",
            "uncollected:number",
            "awaiting_remittance:number:collected but not yet remitted to us",
            "created_day:date",
            "age_days:integer",
        ),
        FINANCE,
        _cod,
        ("fulfillment_shipment",),
    ),
)

BY_NAME = {v.name: v for v in VIEWS}


def views_for(roles) -> list[DataView]:
    roles = set(roles)
    return [v for v in VIEWS if v.roles & roles]


def describe(views: list[DataView]) -> str:
    lines = []
    for v in views:
        lines.append(f"{v.name}: {v.summary}")
        for c in v.columns:
            lines.append(f"  - {c.name} ({c.type}){': ' + c.note if c.note else ''}")
    return "\n".join(lines)


def _vendor(conn) -> str:
    return "sqlite" if conn.vendor == "sqlite" else "postgresql"


def drop_views(conn=default_connection) -> None:
    with conn.cursor() as cur:
        for v in VIEWS:
            cur.execute(f"DROP VIEW IF EXISTS {v.name}")


def create_views(conn=default_connection) -> list[str]:
    """(Re)create every view whose source tables exist; returns the names created. Safe to call
    repeatedly. On PostgreSQL the `ai_reader` role (if it exists) is granted SELECT on them."""
    vendor = _vendor(conn)
    existing = set(conn.introspection.table_names())
    made = []
    with conn.cursor() as cur:
        for v in VIEWS:
            if not set(v.tables) <= existing:
                log.warning("ai_reader: view %s skipped, source tables missing", v.name)
                continue
            cur.execute(f"DROP VIEW IF EXISTS {v.name}")
            cur.execute(f"CREATE VIEW {v.name} AS {v.sql(vendor)}")
            made.append(v.name)
        if vendor == "postgresql" and made:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'ai_reader'")
            if cur.fetchone():
                cur.execute("GRANT USAGE ON SCHEMA public TO ai_reader")
                cur.execute(f"GRANT SELECT ON {', '.join(made)} TO ai_reader")
    return made
