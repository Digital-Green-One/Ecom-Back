"""Create-or-fail import of catalog entities (see `contracts.import_catalog`).

Planning (relation resolution, SKU and barcode collisions) is shared by the dry run and the
apply, so a dry run reports exactly the problems an apply would handle. The apply runs in one
transaction; nothing here de-duplicates across runs, the caller does that.
"""

from collections.abc import Iterable
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.catalog import masters, pricing, services
from apps.catalog.models import (
    Brand,
    Category,
    Product,
    ProductMedia,
    ProductVariant,
    Style,
    TaxRate,
)
from apps.kernel.money import Money

MEDIA_URL_MAX = 500
SKU_MAX = 60
MAX_SUFFIX = 1000
CHUNK = 500  # keeps IN (...) lists under SQLite's variable limit


def _key(entity: str, source_id: str) -> str:
    return f"{entity}:{source_id}"


class _Plan:
    def __init__(self, payload) -> None:
        self.known = dict(payload.known)
        self.created: dict = {}
        self.problems: dict[str, list] = {}
        self.planned = {
            _key(entity, e.source_id)
            for entity, items in (
                ("brand", payload.brands),
                ("category", payload.categories),
                ("style", payload.styles),
                ("taxrate", payload.tax_rates),
                ("product", payload.products),
                ("variant", payload.variants),
            )
            for e in items
        }
        self.taken_skus: set[str] = set()
        self.taken_barcodes: set[str] = set()

    def problem(self, kind: str, item) -> None:
        self.problems.setdefault(kind, []).append(item)

    def resolved(self, key: str | None):
        return self.created.get(key) or self.known.get(key)

    def exists(self, key: str | None) -> bool:
        return key is not None and (self.resolved(key) is not None or key in self.planned)

    def load_collisions(self, payload) -> None:
        skus = sorted({v.sku for v in payload.variants})
        codes = sorted({v.barcode for v in payload.variants if v.barcode})
        for i in range(0, len(skus), CHUNK):
            found = ProductVariant.objects.filter(sku__in=skus[i : i + CHUNK])
            self.taken_skus.update(found.values_list("sku", flat=True))
        for i in range(0, len(codes), CHUNK):
            found = ProductVariant.objects.filter(barcode__in=codes[i : i + CHUNK])
            self.taken_barcodes.update(found.values_list("barcode", flat=True))

    def free_sku(self, sku: str, source_id: str) -> str:
        if sku not in self.taken_skus:
            self.taken_skus.add(sku)
            return sku
        base = sku[: SKU_MAX - 6]
        for n in range(2, MAX_SUFFIX):
            candidate = f"{base}-{n}"
            if (
                candidate in self.taken_skus
                or ProductVariant.objects.filter(sku=candidate).exists()
            ):
                continue
            self.taken_skus.add(candidate)
            self.problem(
                "sku_suffixed", {"variant": source_id, "sku": sku, "imported_as": candidate}
            )
            return candidate
        raise services.SkuConflict(f"no free SKU for {sku!r} after {MAX_SUFFIX} tries")

    def free_barcode(self, code: str | None, source_id: str) -> str | None:
        if not code:
            return None
        if code in self.taken_barcodes:
            self.problem("barcode_taken", {"variant": source_id, "barcode": code})
            return None
        self.taken_barcodes.add(code)
        return code


def _by_parent_first(items: Iterable):
    return sorted(items, key=lambda m: m.parent is not None)


def _masters(plan: _Plan, payload, apply: bool) -> None:
    groups = (
        ("brand", Brand, payload.brands),
        ("category", Category, _by_parent_first(payload.categories)),
        ("style", Style, payload.styles),
        ("taxrate", TaxRate, payload.tax_rates),
    )
    for entity, model, items in groups:
        for item in items:
            data: dict = {"name": item.name, "is_active": item.is_active}
            if entity == "category" and item.parent is not None:
                if not plan.exists(item.parent):
                    plan.problem("unresolved", {"entity": _key(entity, item.source_id)})
                    continue
                if apply:
                    data["parent_id"] = plan.resolved(item.parent)
            if entity == "taxrate":
                data = {
                    "name": f"VAT {item.percent}%",
                    "percent": Decimal(item.percent),
                    "valid_from": timezone.localdate(),
                    "is_active": item.is_active,
                }
            if apply:
                obj = masters.create_master(model, data, entity_type=entity)
                plan.created[_key(entity, item.source_id)] = obj.pk


def _product_data(plan: _Plan, item) -> dict | None:
    refs = {"brand": item.brand, "category": item.category, "tax_rate": item.tax_rate}
    if item.style:
        refs["style"] = item.style
    if any(not plan.exists(k) for k in refs.values()):
        plan.problem("unresolved", {"entity": _key("product", item.source_id)})
        return None
    data = {
        "name": item.name[:255],
        "description": item.description,
        "seo_title": item.seo_title[:70],
        "seo_description": item.seo_description[:160],
        "seo_keywords": item.seo_keywords[:255],
        "video_url": item.video_url,
    }
    for field_name, key in refs.items():
        data[f"{field_name}_id"] = plan.resolved(key)
    return data


def _products(plan: _Plan, payload, apply: bool) -> None:
    plan.load_collisions(payload)
    for item in payload.products:
        data = _product_data(plan, item)
        if data is None:
            continue
        key = _key("product", item.source_id)
        if apply:
            product = services.create_product(data, [])
            if item.status != Product.Status.DRAFT:
                changes = {"status": item.status}
                if item.status == Product.Status.ARCHIVED:
                    changes["archived_at"] = item.archived_at or timezone.now()
                product = services.change_product(
                    product.pk, product.version, changes, action="imported"
                )
            plan.created[key] = product.pk
    starts = {_key("product", p.source_id): p.price_effective_from for p in payload.products}
    for variant in payload.variants:
        product_key = variant.product
        if not plan.exists(product_key):
            plan.problem("unresolved", {"entity": _key("variant", variant.source_id)})
            continue
        sku = plan.free_sku(variant.sku, variant.source_id)
        barcode = plan.free_barcode(variant.barcode, variant.source_id)
        if not apply:
            continue
        product = Product.objects.get(pk=plan.resolved(product_key))
        created = services._create_variant(
            product,
            {
                "sku": sku,
                "barcode": barcode,
                "color": variant.color[:50],
                "size": variant.size[:50],
                "attributes": variant.attributes,
                "is_active": variant.is_active,
            },
        )
        plan.created[_key("variant", variant.source_id)] = created.pk
        if variant.price is not None:
            if variant.price > 0:
                pricing.set_price(
                    created.pk, Money.of(variant.price), starts.get(product_key) or timezone.now()
                )
                plan.created[_key("price", variant.source_id)] = created.pk
            else:
                plan.problem("invalid_price", {"variant": variant.source_id})


def _media(plan: _Plan, payload, apply: bool) -> None:
    primaries: set = set()
    rows = []
    for item in payload.media:
        product_id = plan.resolved(item.product)
        if not plan.exists(item.product) or (item.variant and not plan.exists(item.variant)):
            plan.problem("unresolved", {"entity": _key("media", item.source_id)})
            continue
        if len(item.url) > MEDIA_URL_MAX:
            plan.problem("media_url_too_long", {"media": item.source_id})
            continue
        if not apply:
            continue
        # A product has one primary image; a variant's media is never primary (DB constraints).
        primary = item.is_primary and item.variant is None and product_id not in primaries
        if primary:
            primaries.add(product_id)
        rows.append(
            ProductMedia(
                product_id=product_id,
                variant_id=plan.resolved(item.variant) if item.variant else None,
                url=item.url,  # "/media/<path>": relative, so it bypasses the URLField validator
                alt_text=item.alt_text[:255],
                is_primary=primary,
                sort_order=max(item.sort_order, 0),
            )
        )
        plan.created[_key("media", item.source_id)] = rows[-1].pk
    ProductMedia.objects.bulk_create(rows)


def run(payload, *, apply: bool) -> tuple[dict, list[str], dict]:
    plan = _Plan(payload)
    with transaction.atomic():
        _masters(plan, payload, apply)
        _products(plan, payload, apply)
        _media(plan, payload, apply)
        if apply and plan.created:
            audit.record(
                "catalog.import.applied",
                "import",
                "catalog",
                after={"created": len(plan.created)},
            )
    return plan.created, [], plan.problems
