"""Public surface of the catalog module: functions returning frozen dataclasses, never models.

Other modules (inventory, ordering, importer) import only from here.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from apps.catalog import importing, pricing, seeds, selectors
from apps.catalog.models import ProductVariant
from apps.kernel.money import Money


@dataclass(frozen=True)
class VariantSnapshot:
    variant_id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    sku: str
    barcode: str | None
    color: str
    size: str
    attributes: dict
    is_active: bool
    product_status: str
    tax_percent: Decimal
    is_customizable: bool
    allows_custom_fit: bool = False  # the product accepts a measurement profile


def _snapshot(variant: ProductVariant) -> VariantSnapshot:
    product = variant.product
    return VariantSnapshot(
        variant_id=variant.pk,
        product_id=product.pk,
        product_name=product.name,
        sku=variant.sku,
        barcode=variant.barcode,
        color=variant.color,
        size=variant.size,
        attributes=dict(variant.attributes),
        is_active=variant.is_active,
        product_status=product.status,
        tax_percent=product.tax_rate.percent,
        is_customizable=variant.is_customizable,
        allows_custom_fit=product.allows_custom_fit,
    )


def get_variants(ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, VariantSnapshot]:
    """Snapshots by id; unknown ids are omitted."""
    return {v.pk: _snapshot(v) for v in selectors.variants_with_product(ids)}


def get_current_prices(
    ids: Iterable[uuid.UUID], at: datetime | None = None
) -> dict[uuid.UUID, Money]:
    """Current default-list price per variant; variants without a price are absent."""
    return pricing.current_prices(ids, at)


def resolve_barcode(code: str) -> VariantSnapshot | None:
    variant = selectors.variant_by_barcode(code)
    return None if variant is None else _snapshot(variant)


def vat_component(price: Money, percent: Decimal) -> Money:
    return pricing.vat_component(price, percent)


@dataclass(frozen=True)
class FeedItem:
    variant_id: uuid.UUID
    product_id: uuid.UUID
    product_slug: str
    name: str
    description: str
    brand: str
    sku: str
    barcode: str | None
    color: str
    size: str
    image_url: str
    price: Money


def feed_items() -> list[FeedItem]:
    """Sellable variants for ad feeds: active variants of active products that have an image and
    a current price. A fixed number of queries whatever the catalog size."""
    variants = selectors.feed_variants()
    images = selectors.primary_image_urls({v.product_id for v in variants})
    prices = pricing.current_prices([v.pk for v in variants])
    return [
        FeedItem(
            variant_id=v.pk,
            product_id=v.product_id,
            product_slug=v.product.slug,
            name=v.product.name,
            description=v.product.description,
            brand=v.product.brand.name,
            sku=v.sku,
            barcode=v.barcode,
            color=v.color,
            size=v.size,
            image_url=images[v.product_id],
            price=prices[v.pk],
        )
        for v in variants
        if v.product_id in images and v.pk in prices
    ]


@dataclass(frozen=True)
class FeedReport:
    total: int  # active variants of active products
    included: int
    no_image: int
    no_price: int
    skipped_examples: tuple[str, ...]  # up to 5 product names that were left out


def feed_report() -> FeedReport:
    """Why some sellable variants are not in the ad feeds. Same queries as `feed_items`."""
    variants = selectors.feed_variants()
    images = selectors.primary_image_urls({v.product_id for v in variants})
    prices = pricing.current_prices([v.pk for v in variants])
    no_image = [v for v in variants if v.product_id not in images]
    no_price = [v for v in variants if v.product_id in images and v.pk not in prices]
    skipped = no_image + no_price
    names = tuple(dict.fromkeys(v.product.name for v in skipped))[:5]
    return FeedReport(
        total=len(variants),
        included=len(variants) - len(skipped),
        no_image=len(no_image),
        no_price=len(no_price),
        skipped_examples=names,
    )


def sellable_variant_ids() -> list[uuid.UUID]:
    """Ids of the active variants of active products."""
    return selectors.sellable_variant_ids()


def variant_ids_for_products(
    product_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Variant ids per product (products without variants are omitted)."""
    return selectors.variant_ids_by_product(product_ids)


# --- import (used by the importer module) -------------------------------------------------------
# Entities carry a `source_id` (the key in the foreign system); relations are keys of the form
# "<entity>:<source_pk>" resolved against `CatalogImport.known` (already imported, key -> id) and
# against entities created earlier in the same call. Pure create-or-fail: de-duplication across
# runs is the caller's job (it passes only entities it has not imported yet).


@dataclass(frozen=True)
class ImportMaster:
    source_id: str
    name: str
    is_active: bool = True
    parent: str | None = None  # categories only: "category:<pk>"
    percent: Decimal | None = None  # tax rates only


@dataclass(frozen=True)
class ImportVariant:
    source_id: str
    product: str  # "product:<pk>"
    sku: str
    barcode: str | None = None
    color: str = ""
    size: str = ""
    attributes: dict = field(default_factory=dict)
    is_active: bool = True
    price: Decimal | None = None


@dataclass(frozen=True)
class ImportMedia:
    source_id: str
    product: str  # "product:<pk>"
    url: str
    variant: str | None = None  # "variant:<pk>"
    alt_text: str = ""
    is_primary: bool = False
    sort_order: int = 0


@dataclass(frozen=True)
class ImportProduct:
    source_id: str
    name: str
    brand: str  # "brand:<pk>"
    category: str  # "category:<pk>"
    tax_rate: str  # "taxrate:<percent>"
    style: str | None = None
    description: str = ""
    status: str = "draft"  # draft | active | archived
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    video_url: str = ""
    archived_at: datetime | None = None
    price_effective_from: datetime | None = None


@dataclass(frozen=True)
class CatalogImport:
    known: dict[str, uuid.UUID] = field(default_factory=dict)
    brands: tuple[ImportMaster, ...] = ()
    categories: tuple[ImportMaster, ...] = ()
    styles: tuple[ImportMaster, ...] = ()
    tax_rates: tuple[ImportMaster, ...] = ()
    products: tuple[ImportProduct, ...] = ()
    variants: tuple[ImportVariant, ...] = ()
    media: tuple[ImportMedia, ...] = ()


@dataclass(frozen=True)
class CatalogImportReport:
    created: dict[str, uuid.UUID]  # "<entity>:<source_pk>" -> new id (empty on a dry run)
    skipped: list[str]
    problems: dict


def import_catalog(payload: CatalogImport, *, apply: bool) -> CatalogImportReport:
    """Create the payload's entities (one transaction); with `apply=False` only validate/plan."""
    created, skipped, problems = importing.run(payload, apply=apply)
    return CatalogImportReport(created, skipped, problems)


def seed_catalog() -> dict[str, int]:
    """Dev-only demo catalog (idempotent); `seed_dev_data` calls it, never production code."""
    return seeds.seed_catalog()


@dataclass(frozen=True)
class ProductSummary:
    """A storefront card: only active products are summarised."""

    product_id: uuid.UUID
    name: str
    slug: str
    image_url: str | None
    price: Decimal | None  # lowest current price of the active variants
    variant_ids: tuple[uuid.UUID, ...]  # the active variants


def product_summaries(ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, ProductSummary]:
    """Cards for the active products among `ids` (draft, archived and unknown ids are omitted)."""
    ids = list(ids)
    rows = selectors.list_products(staff=False).filter(pk__in=ids)
    variants: dict[uuid.UUID, list[uuid.UUID]] = {}
    active = ProductVariant.objects.filter(product_id__in=ids, is_active=True)
    for product_id, variant_id in active.order_by("created_at", "id").values_list(
        "product_id", "id"
    ):
        variants.setdefault(product_id, []).append(variant_id)
    return {
        p.pk: ProductSummary(
            p.pk,
            p.name,
            p.slug,
            p.primary_image_url,
            p.price_amount,
            tuple(variants.get(p.pk, ())),
        )
        for p in rows
    }


def categories_for_products(ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, tuple[uuid.UUID, str]]:
    """product_id -> (category_id, category name); unknown ids are omitted."""
    from apps.catalog.models import Product

    rows = Product.objects.filter(pk__in=list(ids)).select_related("category")
    return {p.pk: (p.category_id, p.category.name) for p in rows}


def search_variants(q: str, limit: int = 10) -> list[VariantSnapshot]:
    """Staff search over non-archived products by name, product code, SKU or barcode (substring,
    case-insensitive); variants ordered by product name then SKU, at most `limit` (capped at 50)."""
    from django.db.models import Q

    q = q.strip()
    if not q:
        return []
    rows = (
        ProductVariant.objects.select_related("product", "product__tax_rate")
        .exclude(product__status="archived")
        .filter(
            Q(product__name__icontains=q)
            | Q(product__product_code__icontains=q)
            | Q(sku__icontains=q)
            | Q(barcode__icontains=q)
        )
        .order_by("product__name", "sku")[: max(1, min(limit, 50))]
    )
    return [_snapshot(v) for v in rows]


def seed_catalog_demo() -> dict[str, int]:
    """Dev-only richer demo catalog on top of `seed_catalog` (idempotent)."""
    return seeds.seed_catalog_demo()


def product_ids_by_name(names: Iterable[str] | None = None) -> dict[str, uuid.UUID]:
    """Product ids keyed by product name (all products, or just `names`); for the dev seeders."""
    from apps.catalog.models import Product

    rows = Product.objects.all()
    if names is not None:
        rows = rows.filter(name__in=list(names))
    return dict(rows.values_list("name", "id"))


def product_variants(product_id: uuid.UUID) -> list[VariantSnapshot]:
    """Every variant of the product (404 PRODUCT_NOT_FOUND if unknown), oldest first."""
    return [_snapshot(v) for v in selectors.product_variants(product_id)]


def price_histories(
    variant_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, list[tuple[datetime, Decimal]]]:
    """Default-list price changes per variant, oldest first: (effective_from, amount)."""
    return selectors.price_histories(variant_ids)
