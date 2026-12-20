"""Reads for the catalog module (the API layer never touches `Model.objects`)."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.db.models import (
    Count,
    DecimalField,
    Exists,
    F,
    Max,
    Min,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    Value,
)
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.catalog import pricing
from apps.catalog.models import (
    Brand,
    Category,
    FabricType,
    Price,
    Product,
    ProductMedia,
    ProductVariant,
    Style,
    TaxRate,
)
from apps.catalog.services import ProductNotFound
from apps.kernel.errors import ApiError
from apps.kernel.models import VersionedModel

# --- masters ----------------------------------------------------------------------------------


class NotFound(ApiError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("NOT_FOUND", 404, detail)


class VariantNotFound(ApiError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("VARIANT_NOT_FOUND", 404, detail)


class MediaNotFound(ApiError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("MEDIA_NOT_FOUND", 404, detail)


class BarcodeNotFound(ApiError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("BARCODE_NOT_FOUND", 404, detail)


@dataclass(frozen=True)
class MasterSpec:
    key: str  # URL segment
    entity_type: str  # audit entity type
    model: type[VersionedModel]
    orderings: tuple[str, ...]  # allow-list; the first is the default

    @property
    def has_parent(self) -> bool:
        return any(f.name == "parent" for f in self.model._meta.fields)


_BY_NAME = ("name", "created_at")
_BY_ORDER = ("display_order", "name", "created_at")
BRAND = MasterSpec("brands", "brand", Brand, _BY_NAME)
CATEGORY = MasterSpec("categories", "category", Category, _BY_ORDER)
STYLE = MasterSpec("styles", "style", Style, _BY_ORDER)
FABRIC_TYPE = MasterSpec("fabric-types", "fabric_type", FabricType, _BY_NAME)
TAX_RATE = MasterSpec("tax-rates", "tax_rate", TaxRate, _BY_NAME)
MASTER_SPECS = (BRAND, CATEGORY, STYLE, FABRIC_TYPE, TAX_RATE)


def list_active(model: type[VersionedModel]) -> QuerySet:
    """Active rows of a master model, ordered for display where the model has an order."""
    ordering = [f for f in ("display_order", "name") if f in {x.name for x in model._meta.fields}]
    return model.objects.filter(is_active=True).order_by(*ordering, "id")


def list_masters(
    spec: MasterSpec,
    *,
    include_inactive: bool = False,
    is_active: bool | None = None,
    search: str = "",
    parent_id: uuid.UUID | None = None,
    roots_only: bool = False,
    with_products_in_category: uuid.UUID | None = None,
) -> QuerySet:
    queryset = spec.model.objects.all()
    if not include_inactive:
        queryset = queryset.filter(is_active=True)
    elif is_active is not None:
        queryset = queryset.filter(is_active=is_active)
    if search:
        queryset = queryset.filter(name__icontains=search)
    if spec.has_parent:
        if parent_id is not None:
            queryset = queryset.filter(parent_id=parent_id)
        elif roots_only:
            queryset = queryset.filter(parent__isnull=True)
    if with_products_in_category is not None and spec is BRAND:
        # Storefront facet: only brands that have active products in this category (a root
        # category also counts its children), so the brand filter follows the chosen category.
        in_category = Product.objects.filter(
            brand_id=OuterRef("pk"), status=Product.Status.ACTIVE
        ).filter(
            Q(category_id=with_products_in_category)
            | Q(category__parent_id=with_products_in_category)
        )
        queryset = queryset.filter(Exists(in_category))
    return queryset.order_by(*(f for f in spec.orderings[:1]), "id")


def get_master(spec: MasterSpec, pk, *, include_inactive: bool) -> VersionedModel:
    """One master row; inactive rows are 404 unless `include_inactive` (staff)."""
    try:
        key = pk if isinstance(pk, uuid.UUID) else uuid.UUID(str(pk))
    except ValueError:
        raise NotFound(f"{spec.entity_type} {pk} does not exist") from None
    queryset = spec.model.objects.filter(pk=key)
    if not include_inactive:
        queryset = queryset.filter(is_active=True)
    found = queryset.first()
    if found is None:
        raise NotFound(f"{spec.entity_type} {pk} does not exist")
    return found


# --- products ---------------------------------------------------------------------------------

PRICE_SORT_SENTINEL = Decimal("999999999999")  # unpriced products sort after every real price


def _current_price_subquery(at: datetime):
    latest = (
        Price.objects.filter(
            price_list_id=OuterRef("price_list_id"),
            variant_id=OuterRef("variant_id"),
            effective_from__lte=at,
        )
        .order_by("-effective_from")
        .values("effective_from")[:1]
    )
    return Subquery(
        Price.objects.filter(
            variant__product_id=OuterRef("pk"),
            variant__is_active=True,
            price_list__is_default=True,
            effective_from__lte=at,
            effective_from=Subquery(latest),
        )
        .order_by("amount")
        .values("amount")[:1],
        output_field=DecimalField(max_digits=19, decimal_places=4),
    )


def list_products(
    *,
    staff: bool,
    statuses: Iterable[str] = (),
    include_archived: bool = False,
    category_ids: Iterable[uuid.UUID] = (),
    brand_ids: Iterable[uuid.UUID] = (),
    style_ids: Iterable[uuid.UUID] = (),
    colors: Iterable[str] = (),
    sizes: Iterable[str] = (),
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    variant_ids: Iterable[uuid.UUID] | None = None,
    search: str = "",
) -> QuerySet:
    """Product rows with `price_amount` (lowest current default-list price of active variants),
    `price_sort` and `primary_image_url` annotated: a constant number of queries for any page."""
    statuses, categories = list(statuses), list(category_ids)
    queryset = Product.objects.select_related("brand", "category").annotate(
        price_amount=_current_price_subquery(timezone.now()),
        primary_image_url=Subquery(
            ProductMedia.objects.filter(
                product_id=OuterRef("pk"), is_primary=True, variant__isnull=True
            ).values("url")[:1]
        ),
    )
    queryset = queryset.annotate(
        price_sort=Coalesce(
            F("price_amount"),
            Value(PRICE_SORT_SENTINEL),
            output_field=DecimalField(max_digits=19, decimal_places=4),
        )
    )
    if not staff:
        queryset = queryset.filter(status=Product.Status.ACTIVE)
    elif statuses:
        queryset = queryset.filter(status__in=statuses)
    elif not include_archived:
        queryset = queryset.exclude(status=Product.Status.ARCHIVED)
    if categories:  # a root category also matches its children
        queryset = queryset.filter(
            Q(category_id__in=categories) | Q(category__parent_id__in=categories)
        )
    if brand_ids := list(brand_ids):
        queryset = queryset.filter(brand_id__in=brand_ids)
    if style_ids := list(style_ids):
        queryset = queryset.filter(style_id__in=style_ids)
    if colors := list(colors):
        queryset = queryset.filter(Exists(_variants(staff).filter(color__in=colors)))
    if sizes := list(sizes):
        queryset = queryset.filter(Exists(_variants(staff).filter(size__in=sizes)))
    if min_price is not None:
        queryset = queryset.filter(price_amount__gte=min_price)
    if max_price is not None:
        queryset = queryset.filter(price_amount__lte=max_price)
    if variant_ids is not None:
        queryset = queryset.filter(Exists(_variants(staff).filter(pk__in=list(variant_ids))))
    if search:
        queryset = queryset.filter(
            Q(name__icontains=search)
            | Q(slug__icontains=search)
            | Q(product_code__icontains=search)
            | Exists(
                _variants(staff).filter(Q(sku__icontains=search) | Q(barcode__icontains=search))
            )
        )
    return queryset.order_by("name", "id")


SIZE_ORDER = ("xxs", "xs", "s", "m", "l", "xl", "xxl", "xxxl")


def _size_key(size: str) -> tuple:
    lowered = size.lower()
    if lowered in SIZE_ORDER:
        return (0, SIZE_ORDER.index(lowered), "")
    return (1, 0, lowered)


def product_facets(
    *,
    category_ids: Iterable[uuid.UUID] = (),
    brand_ids: Iterable[uuid.UUID] = (),
    search: str = "",
    in_stock_variant_ids: Iterable[uuid.UUID] = (),
) -> dict:
    """Storefront facets over ACTIVE products matching the filters, in a constant number of
    queries: colors/sizes (active variants only) and brands with product counts, the price
    range, and how many products have stock. Brand counts ignore the brand filter itself so the
    brand list stays selectable."""
    base = list_products(staff=False, category_ids=category_ids, brand_ids=brand_ids, search=search)
    unbranded = list_products(staff=False, category_ids=category_ids, search=search)
    base_ids = base.order_by().values("pk")
    variants = ProductVariant.objects.filter(is_active=True, product_id__in=base_ids)

    def counted(field: str) -> list[dict]:
        rows = (
            variants.exclude(**{field: ""})
            .values(field)
            .annotate(count=Count("product_id", distinct=True))
        )
        return [{"value": row[field], "count": row["count"]} for row in rows]

    sizes = sorted(counted("size"), key=lambda row: _size_key(row["value"]))
    colors = sorted(counted("color"), key=lambda row: row["value"].lower())
    brands = (
        Product.objects.filter(pk__in=unbranded.order_by().values("pk"))
        .values("brand_id", "brand__name")
        .annotate(count=Count("pk"))
        .order_by("brand__name", "brand_id")
    )
    price = base.aggregate(low=Min("price_amount"), high=Max("price_amount"))
    in_stock = base.filter(
        Exists(
            ProductVariant.objects.filter(
                product_id=OuterRef("pk"),
                is_active=True,
                pk__in=list(in_stock_variant_ids),
            )
        )
    ).count()
    return {
        "colors": colors,
        "sizes": sizes,
        "brands": [
            {"id": row["brand_id"], "name": row["brand__name"], "count": row["count"]}
            for row in brands
        ],
        "price_min": price["low"],
        "price_max": price["high"],
        "in_stock_count": in_stock,
    }


def _variants(staff: bool) -> QuerySet:
    queryset = ProductVariant.objects.filter(product_id=OuterRef("pk"))
    return queryset if staff else queryset.filter(is_active=True)


def get_product(ref, *, staff: bool) -> Product:
    """A product by UUID or slug with variants, media and master refs loaded.

    Non-staff only see `active` products (a draft or archived one is 404, never 403).
    """
    try:
        lookup = Q(pk=ref if isinstance(ref, uuid.UUID) else uuid.UUID(str(ref)))
    except ValueError:
        lookup = Q(slug=str(ref))
    variants = ProductVariant.objects.order_by("created_at", "id")
    if not staff:
        variants = variants.filter(is_active=True)
    queryset = (
        Product.objects.filter(lookup)
        .select_related("brand", "category", "style", "fabric_type", "tax_rate")
        .prefetch_related(Prefetch("variants", queryset=variants), "media")
    )
    if not staff:
        queryset = queryset.filter(status=Product.Status.ACTIVE)
    product = queryset.first()
    if product is None:
        raise ProductNotFound(f"product {ref} does not exist")
    return product


def prices_for(variants: Iterable[ProductVariant]) -> dict:
    """Current default-list price per variant id in one query (see `pricing.current_prices`)."""
    return pricing.current_prices([v.pk for v in variants])


def get_variant(variant_id) -> ProductVariant:
    found = ProductVariant.objects.filter(pk=variant_id).select_related("product").first()
    if found is None:
        raise VariantNotFound(f"variant {variant_id} does not exist")
    return found


def price_history(variant_id) -> QuerySet:
    """Every price of the variant on the default list, newest first (404 if no such variant)."""
    get_variant(variant_id)
    return Price.objects.filter(variant_id=variant_id, price_list__is_default=True).order_by(
        "-effective_from", "id"
    )


def get_media(media_id) -> ProductMedia:
    found = ProductMedia.objects.filter(pk=media_id).first()
    if found is None:
        raise MediaNotFound(f"media {media_id} does not exist")
    return found


def variants_with_product(variant_ids: Iterable[uuid.UUID]) -> QuerySet:
    """Variants with their product and tax rate joined: one query for any number of ids."""
    return ProductVariant.objects.filter(pk__in=list(variant_ids)).select_related(
        "product", "product__tax_rate"
    )


def variant_by_barcode(code: str) -> ProductVariant | None:
    if not code:
        return None
    return (
        ProductVariant.objects.filter(barcode=code)
        .select_related("product", "product__tax_rate")
        .first()
    )


def variant_ids_by_product(product_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    result: dict[uuid.UUID, list[uuid.UUID]] = {}
    rows = (
        ProductVariant.objects.filter(product_id__in=list(product_ids))
        .order_by("created_at", "id")
        .values_list("product_id", "id")
    )
    for product_id, variant_id in rows:
        result.setdefault(product_id, []).append(variant_id)
    return result


def sellable_variant_ids() -> list[uuid.UUID]:
    """Active variants of active products, oldest first (seeding and diagnostics)."""
    return list(
        ProductVariant.objects.filter(is_active=True, product__status=Product.Status.ACTIVE)
        .order_by("created_at", "id")
        .values_list("id", flat=True)
    )


def product_variants(product_id) -> list[ProductVariant]:
    """All variants of a product (active or not), oldest first; 404 if the product is unknown."""
    return list(get_product(product_id, staff=True).variants.all())


def price_histories(variant_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, list[tuple]]:
    """Default-list prices per variant, oldest first, as (effective_from, amount); one query."""
    rows = Price.objects.filter(variant_id__in=list(variant_ids), price_list__is_default=True)
    result: dict[uuid.UUID, list[tuple]] = {}
    for variant_id, at, amount in rows.order_by("effective_from", "id").values_list(
        "variant_id", "effective_from", "amount"
    ):
        result.setdefault(variant_id, []).append((at, amount))
    return result


def search_variants(term: str, limit: int = 10):
    """Active variants whose product name, SKU or barcode contains `term` (staff pickers)."""
    return list(
        ProductVariant.objects.filter(is_active=True)
        .filter(
            Q(sku__icontains=term) | Q(barcode__icontains=term) | Q(product__name__icontains=term)
        )
        .exclude(product__status="archived")
        .select_related("product")
        .order_by("product__name", "sku")[:limit]
    )


def feed_variants() -> list[ProductVariant]:
    """Active variants of active products with product and brand joined (product feeds)."""
    return list(
        ProductVariant.objects.filter(is_active=True, product__status=Product.Status.ACTIVE)
        .select_related("product", "product__brand")
        .order_by("created_at", "id")
    )


def primary_image_urls(product_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """First image url per product (primary first, then sort order); one query."""
    result: dict[uuid.UUID, str] = {}
    rows = (
        ProductMedia.objects.filter(product_id__in=list(product_ids), kind=ProductMedia.Kind.IMAGE)
        .order_by("-is_primary", "sort_order", "created_at", "id")
        .values_list("product_id", "url")
    )
    for product_id, url in rows:
        result.setdefault(product_id, url)
    return result
