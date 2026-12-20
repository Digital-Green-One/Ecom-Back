"""Product feed rows (one per sellable variant) and their Google RSS / Meta CSV renderings.

Item id is the variant id; `item_group_id` is the product id, so ads can group variants. Pure
functions over frozen dataclasses: data comes from catalog and inventory contracts only.
"""

import csv
import io
import re
from dataclasses import dataclass
from html import unescape
from xml.etree import ElementTree as ET

from apps.catalog import contracts as catalog
from apps.inventory import contracts as inventory

DESCRIPTION_MAX = 5000
G_NS = "http://base.google.com/ns/1.0"
CSV_COLUMNS = [
    "id",
    "title",
    "description",
    "availability",
    "condition",
    "price",
    "link",
    "image_link",
    "brand",
    "gtin",
    "color",
    "size",
    "item_group_id",
]


@dataclass(frozen=True)
class Row:
    id: str
    title: str
    description: str
    link: str
    image_link: str
    availability: str
    price: str
    brand: str
    color: str
    size: str
    gtin: str
    item_group_id: str


def plain_text(value: str, limit: int = DESCRIPTION_MAX) -> str:
    text = unescape(re.sub(r"<[^>]*>", " ", value or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def build_rows(base_url: str) -> list[Row]:
    items = catalog.feed_items()
    stock = inventory.get_availability([i.variant_id for i in items]) if items else {}
    base = base_url.rstrip("/")
    return [
        Row(
            id=str(i.variant_id),
            title=i.name[:150],
            description=plain_text(i.description) or i.name,
            link=f"{base}/products/{i.product_slug}",
            image_link=i.image_url,
            availability="in stock" if stock.get(i.variant_id, 0) > 0 else "out of stock",
            price=f"{i.price.amount} {i.price.currency}",
            brand=i.brand,
            color=i.color,
            size=i.size,
            gtin=i.barcode or "",
            item_group_id=str(i.product_id),
        )
        for i in items
    ]


def render_google(rows: list[Row], base_url: str) -> bytes:
    ET.register_namespace("g", G_NS)
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "Product feed"
    ET.SubElement(channel, "link").text = base_url
    ET.SubElement(channel, "description").text = "Product feed"
    for r in rows:
        item = ET.SubElement(channel, "item")
        fields = [
            ("id", r.id),
            ("title", r.title),
            ("description", r.description),
            ("link", r.link),
            ("image_link", r.image_link),
            ("availability", r.availability),
            ("price", r.price),
            ("brand", r.brand),
            ("condition", "new"),
            ("color", r.color),
            ("size", r.size),
            ("gtin", r.gtin),
            ("item_group_id", r.item_group_id),
        ]
        for name, value in fields:
            if value:
                ET.SubElement(item, f"{{{G_NS}}}{name}").text = value
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def render_meta(rows: list[Row]) -> str:
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for r in rows:
        values = {**r.__dict__, "condition": "new"}
        writer.writerow([values[c] for c in CSV_COLUMNS])
    return out.getvalue()


def status(configured: bool) -> dict:
    """Numbers for the admin health card: what the feeds contain and why items were skipped."""
    report = catalog.feed_report()
    items = catalog.feed_items() if report.included else []
    stock = inventory.get_availability([i.variant_id for i in items]) if items else {}
    return {
        "configured": configured,
        "total": report.total,
        "included": report.included,
        "in_stock": sum(1 for i in items if stock.get(i.variant_id, 0) > 0),
        "no_image": report.no_image,
        "no_price": report.no_price,
        "skipped_examples": list(report.skipped_examples),
    }
