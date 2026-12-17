"""Pure mapping from `ecom-main` dump rows to the owner apps' import payloads (no DB access).

Entity keys are "<entity>:<source_pk>" (the importer's mapping table stores the two halves).
Source facts: brands/categories/styles/products/variants/images from `products.*`, stores,
barcodes and stock lots from `warehouse.*`; every other model is ignored (and counted).
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.catalog.contracts import (
    ImportMaster,
    ImportMedia,
    ImportProduct,
    ImportVariant,
)
from apps.inventory.contracts import ImportStockLine, ImportStore

SOURCE = "ecom-main"
KNOWN_MODELS = {
    "products.brand",
    "products.category",
    "products.style",
    "products.product",
    "products.productvariant",
    "products.productimage",
    "products.productvariantimage",
    "warehouse.store",
    "warehouse.barcode",
    "warehouse.barcodestock",
}
MEDIA_PREFIX = "/media/"
EXTRA_SIZE_FIELDS = ("abaya_size", "length", "shoulder", "bust", "hip", "sleeves")


@dataclass
class Collected:
    rows: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    ignored: Counter = field(default_factory=Counter)

    def add(self, obj: dict) -> None:
        model = str(obj["model"]).lower()
        if model in KNOWN_MODELS:
            self.rows[model].append({"pk": obj.get("pk"), **obj.get("fields", {})})
        else:
            self.ignored[model] += 1


def collect(objects: Iterable[dict]) -> Collected:
    collected = Collected()
    for obj in objects:
        collected.add(obj)
    return collected


@dataclass
class Mapped:
    brands: list[ImportMaster] = field(default_factory=list)
    categories: list[ImportMaster] = field(default_factory=list)
    styles: list[ImportMaster] = field(default_factory=list)
    tax_rates: list[ImportMaster] = field(default_factory=list)
    products: list[ImportProduct] = field(default_factory=list)
    variants: list[ImportVariant] = field(default_factory=list)
    media: list[ImportMedia] = field(default_factory=list)
    stores: list[ImportStore] = field(default_factory=list)
    stock: list[ImportStockLine] = field(default_factory=list)
    problems: dict[str, list] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def problem(self, kind: str, item) -> None:
        self.problems.setdefault(kind, []).append(item)


def _s(value) -> str:
    return "" if value is None else str(value)


def _dec(value) -> Decimal | None:
    try:
        return None if value in (None, "") else Decimal(str(value))
    except InvalidOperation:
        return None


def _dt(value) -> datetime | None:
    parsed = parse_datetime(value) if isinstance(value, str) else None
    if parsed is not None and timezone.is_naive(parsed):
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _active(row: dict) -> bool:
    return bool(row.get("is_active", True)) and not row.get("deleted_at")


def is_valid_ean13(code: str) -> bool:
    if not (len(code) == 13 and code.isascii() and code.isdigit()):
        return False
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(code[:12]))
    return str((10 - total % 10) % 10) == code[12]


def _media_url(path) -> str:
    return MEDIA_PREFIX + str(path).lstrip("/")


def _attributes(row: dict) -> dict:
    raw = row.get("attributes")
    attrs = {
        str(k)[:50]: v
        for k, v in (raw.items() if isinstance(raw, dict) else ())
        if k and (v is None or isinstance(v, str | int | float | bool))
    }
    for name in EXTRA_SIZE_FIELDS:
        if row.get(name):
            attrs.setdefault(name, row[name])
    return dict(list(attrs.items())[:20])


def _barcodes(collected: Collected, out: Mapped) -> dict[str, str]:
    """variant pk -> barcode; duplicates reported (newest wins), invalid EAN-13 kept, reported."""
    sku_to_variant = {}
    for v in sorted(collected.rows["products.productvariant"], key=lambda r: not _active(r)):
        sku_to_variant.setdefault(v.get("sku"), v["pk"])
    by_number: dict[str, list[tuple]] = defaultdict(list)
    for b in collected.rows["warehouse.barcode"]:
        number = _s(b.get("barcode_number")).strip()
        variant = b.get("variant") or sku_to_variant.get(b.get("variant_sku"))
        if not number or variant is None:
            continue
        by_number[number].append((_s(b.get("created_at")), str(b["pk"]), str(variant)))
    winners: dict[str, list[tuple]] = defaultdict(list)  # variant -> [(created, pk, number)]
    for number, rows in sorted(by_number.items()):
        rows.sort(reverse=True)  # newest first
        if len(rows) > 1:
            out.problem(
                "duplicate_barcodes",
                {
                    "barcode": number,
                    "kept_variant": rows[0][2],
                    "dropped_variants": [r[2] for r in rows[1:]],
                },
            )
        if not is_valid_ean13(number):
            out.problem("invalid_barcodes", {"barcode": number, "variant": rows[0][2]})
        winners[rows[0][2]].append((rows[0][0], rows[0][1], number))
    result = {}
    for variant, items in winners.items():
        items.sort(reverse=True)
        result[variant] = items[0][2]
        for extra in items[1:]:
            out.problem("variant_extra_barcodes", {"variant": variant, "dropped": extra[2]})
    return result


def _stock(collected: Collected, out: Mapped, include_pre_batch: bool) -> None:
    barcode_variant = {}
    sku_to_variant = {}
    for v in sorted(collected.rows["products.productvariant"], key=lambda r: not _active(r)):
        sku_to_variant.setdefault(v.get("sku"), v["pk"])
    for b in collected.rows["warehouse.barcode"]:
        barcode_variant[b["pk"]] = b.get("variant") or sku_to_variant.get(b.get("variant_sku"))
    batched: Counter = Counter()
    pre_batch: Counter = Counter()
    for lot in collected.rows["warehouse.barcodestock"]:
        variant, store = barcode_variant.get(lot.get("barcode")), lot.get("store")
        qty = int(lot.get("quantity") or 0)
        if variant is None:
            out.problem("stock_without_variant", {"lot": lot["pk"], "qty": qty})
        elif store is None:
            out.problem("stock_without_store", {"lot": lot["pk"], "variant": variant, "qty": qty})
        elif lot.get("batch") is None:
            pre_batch[(variant, store)] += qty
        else:
            batched[(variant, store)] += qty
    for (variant, store), qty in sorted(pre_batch.items(), key=str):
        if qty > 0:
            out.problem(
                "pre_batch_stock",
                {
                    "variant": str(variant),
                    "store": str(store),
                    "qty": qty,
                    "imported": include_pre_batch,
                },
            )
    totals = Counter(batched)
    if include_pre_batch:
        totals.update(pre_batch)
    for (variant, store), qty in sorted(totals.items(), key=str):
        if qty > 0:
            out.stock.append(
                ImportStockLine(f"{variant}:{store}", f"variant:{variant}", f"store:{store}", qty)
            )


def map_dump(collected: Collected, *, include_pre_batch: bool = False) -> Mapped:
    out = Mapped()
    rows = collected.rows
    for model, count in sorted(collected.ignored.items()):
        out.notes.append(f"ignored {count} row(s) of unknown model {model}")

    for r in sorted(rows["products.brand"], key=lambda r: str(r["pk"])):
        out.brands.append(ImportMaster(str(r["pk"]), _s(r.get("name")), _active(r)))
    for r in sorted(rows["products.category"], key=lambda r: str(r["pk"])):
        parent = f"category:{r['parent']}" if r.get("parent") is not None else None
        out.categories.append(ImportMaster(str(r["pk"]), _s(r.get("name")), _active(r), parent))
    for r in sorted(rows["products.style"], key=lambda r: str(r["pk"])):
        out.styles.append(
            ImportMaster(str(r["pk"]), _s(r.get("name")), bool(r.get("is_active", True)))
        )

    percents = {
        (_dec(p.get("vat_percentage")) or Decimal(0)).quantize(Decimal("0.01"))
        for p in rows["products.product"]
    }
    for percent in sorted(percents):
        out.tax_rates.append(ImportMaster(str(percent), f"VAT {percent}%", percent=percent))

    now = timezone.now()
    price_of: dict[str, Decimal | None] = {}
    for p in sorted(rows["products.product"], key=lambda r: str(r["pk"])):
        pk = str(p["pk"])
        percent = (_dec(p.get("vat_percentage")) or Decimal(0)).quantize(Decimal("0.01"))
        active = _active(p)
        started = _dt(p.get("created_at"))
        price_of[pk] = _dec(p.get("price"))
        if p.get("discount_price") is not None:
            out.problem(
                "promotion_candidates",
                {
                    "product": pk,
                    "price": _s(p.get("price")),
                    "discount_price": _s(p["discount_price"]),
                },
            )
        leaf = p.get("sub_category") or p.get("category")
        out.products.append(
            ImportProduct(
                source_id=pk,
                name=_s(p.get("name")),
                brand=f"brand:{p.get('brand')}",
                category=f"category:{leaf}",
                tax_rate=f"taxrate:{percent}",
                style=f"style:{p['style']}" if p.get("style") is not None else None,
                description=_s(p.get("description")),
                status="active" if active else "archived",
                seo_title=_s(p.get("meta_title")),
                seo_description=_s(p.get("meta_description")),
                seo_keywords=_s(p.get("meta_keywords")),
                video_url=_s(p.get("video_url")),
                archived_at=None if active else (_dt(p.get("deleted_at")) or now),
                price_effective_from=started if started and started <= now else None,
            )
        )

    barcodes = _barcodes(collected, out)
    # active variants first: the owner suffixes the SKU of a later row that collides
    for v in sorted(rows["products.productvariant"], key=lambda r: (not _active(r), str(r["pk"]))):
        pk = str(v["pk"])
        out.variants.append(
            ImportVariant(
                source_id=pk,
                product=f"product:{v.get('product')}",
                sku=_s(v.get("sku")),
                barcode=barcodes.get(pk),
                color=_s(v.get("color")),
                size=_s(v.get("size")) or _s(v.get("abaya_size")),
                attributes=_attributes(v),
                is_active=_active(v),
                price=price_of.get(str(v.get("product"))),
            )
        )

    variant_product = {str(v["pk"]): str(v.get("product")) for v in rows["products.productvariant"]}
    for i in sorted(rows["products.productimage"], key=lambda r: str(r["pk"])):
        out.media.append(
            ImportMedia(
                f"pimage-{i['pk']}",
                f"product:{i.get('product')}",
                _media_url(i.get("image")),
                is_primary=bool(i.get("is_primary")),
                sort_order=0 if i.get("is_primary") else 1,
            )
        )
    for i in sorted(rows["products.productvariantimage"], key=lambda r: str(r["pk"])):
        product = variant_product.get(str(i.get("variant")))
        if product is None:
            out.problem("media_without_variant", {"image": i["pk"]})
            continue
        out.media.append(
            ImportMedia(
                f"vimage-{i['pk']}",
                f"product:{product}",
                _media_url(i.get("image")),
                variant=f"variant:{i.get('variant')}",
                alt_text=_s(i.get("alt_text")),
                sort_order=2,
            )
        )

    for s in sorted(rows["warehouse.store"], key=lambda r: str(r["pk"])):
        address = ", ".join(x for x in (_s(s.get("location")), _s(s.get("address"))) if x)
        out.stores.append(
            ImportStore(
                str(s["pk"]),
                _s(s.get("name")),
                address,
                _s(s.get("mobile")),
                bool(s.get("is_active", True)),
            )
        )
    _stock(collected, out, include_pre_batch)
    return out
