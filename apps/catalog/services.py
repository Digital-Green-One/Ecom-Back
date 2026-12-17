"""Writes for products, variants and media. Services own `transaction.atomic`.

Uniqueness (slug, product code, SKU, barcode) is decided by the database. These functions only
propose values, and on an `IntegrityError` re-query the specific unique value outside the failed
savepoint to learn what collided. Retry loops are bounded by `MAX_ATTEMPTS`; every candidate is
recomputed from its base, so suffixes never stack.
"""

import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.text import slugify

from apps.audit import contracts as audit
from apps.catalog import identifiers, masters
from apps.catalog.barcodes import allocate_barcode
from apps.catalog.models import Product, ProductMedia, ProductVariant, validate_attributes
from apps.kernel.errors import ApiError
from apps.kernel.models import VersionedModel

MAX_ATTEMPTS = 5
SKU_BASE_MAX = 54  # leaves room for a "-NNN" suffix inside the 60-char column

# Never settable through create/update: identity, version, and (for products) the lifecycle,
# which only `publishing` may change so the publish rules cannot be bypassed.
_PRODUCT_FROZEN = {"id", "pk", "version", "created_at", "updated_at", "product_code", "slug"}
_PRODUCT_LIFECYCLE = {"status", "archived_at"}
_VARIANT_FROZEN = {
    "id",
    "pk",
    "version",
    "created_at",
    "updated_at",
    "product",
    "product_id",
    "sku",
    "barcode",
}


class ProductNotFound(ApiError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("PRODUCT_NOT_FOUND", 404, detail)


class SkuConflict(ApiError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("SKU_CONFLICT", 409, detail)


class BarcodeConflict(ApiError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("BARCODE_CONFLICT", 409, detail)


def _snapshot(obj: VersionedModel) -> dict:
    return masters._snapshot(obj)


def _get_product(product_id, *, lock: bool = False) -> Product:
    queryset = Product.objects.select_for_update() if lock else Product.objects
    try:
        return queryset.get(pk=product_id)
    except Product.DoesNotExist:
        raise ProductNotFound(f"product {product_id} does not exist") from None


def _default_seo(product: Product) -> None:
    site = settings.SITE_NAME
    brand, category = product.brand.name, product.category.name
    if not product.seo_title:
        product.seo_title = f"{product.name[:45]} | {site}"[:70]
    if not product.seo_description:
        product.seo_description = (
            product.description[:160] or f"Shop {product.name} by {brand} at {site}."[:160]
        )
    if not product.seo_keywords:
        product.seo_keywords = ", ".join([product.name, category, brand, site])[:255]


# --- products ---------------------------------------------------------------------------------


def create_product(data: dict, variants: list[dict]) -> Product:
    """Create a draft product and its variants atomically.

    Slug and product code collisions share one bounded retry loop; which one collided is decided
    by re-querying that value after the failed insert.
    """
    data = {k: v for k, v in data.items() if k not in _PRODUCT_FROZEN | _PRODUCT_LIFECYCLE}
    with transaction.atomic():
        product = Product(**data)
        product.status = Product.Status.DRAFT
        base = slugify(product.name, allow_unicode=True) or "product"
        product.slug = masters.unique_slug(Product, base)
        product.product_code = identifiers.new_product_code()
        _default_seo(product)
        product.clean_fields()
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if attempt > 1:
                product.slug = masters.unique_slug(Product, base)
                product.product_code = identifiers.new_product_code()
            try:
                with transaction.atomic():  # savepoint: a failed insert must not poison the txn
                    product.save(force_insert=True)
            except IntegrityError:
                taken = (
                    Product.objects.filter(slug=product.slug).exists()
                    or Product.objects.filter(product_code=product.product_code).exists()
                )
                if not taken:
                    raise
                continue
            break
        else:
            raise masters.SlugExhausted(
                f"no free slug/product code for {base!r} after {MAX_ATTEMPTS} tries"
            )
        after = _snapshot(product)
        audit.record("catalog.product.created", "product", str(product.pk), after=after)
        audit.snapshot_revision("product", str(product.pk), product.version, after)
        for variant_data in variants:
            _create_variant(product, variant_data)
    return product


def change_product(
    product_id, expected_version: int, changes: dict, *, action: str = "updated"
) -> Product:
    """Compare-and-set update of any product column (internal: `publishing` uses it for status)."""
    changes = {k: v for k, v in changes.items() if k not in _PRODUCT_FROZEN}
    with transaction.atomic():
        product = _get_product(product_id)
        before = _snapshot(product)
        for key, value in changes.items():
            setattr(product, key, value)
        product.clean_fields()
        product.save_with_version(expected_version)
        after = _snapshot(product)
        audit.record(f"catalog.product.{action}", "product", str(product.pk), before, after)
        audit.snapshot_revision("product", str(product.pk), product.version, after)
    return product


def update_product(product_id, expected_version: int, changes: dict) -> Product:
    """Edit descriptive fields. Code and slug are immutable; status moves only via `publishing`."""
    changes = {k: v for k, v in changes.items() if k not in _PRODUCT_LIFECYCLE}
    return change_product(product_id, expected_version, changes)


# --- variants ---------------------------------------------------------------------------------


def _first_free_sku_index(base: str) -> int:
    """Advisory: the smallest index whose SKU (`base`, `base-2`, ...) is unused (archived too)."""
    pattern = re.compile(rf"^{re.escape(base)}(?:-(\d+))?$")
    used = set()
    for sku in ProductVariant.objects.filter(sku__startswith=base).values_list("sku", flat=True):
        if match := pattern.match(sku):
            used.add(1 if match.group(1) is None else int(match.group(1)))
    index = 1
    while index in used:
        index += 1
    return index


def _sku_candidate(base: str, attempt: int) -> str:
    """Recomputed from the base each attempt; `attempt` guarantees progress on a stale guess."""
    index = max(_first_free_sku_index(base), attempt)
    return base if index == 1 else f"{base}-{index}"


def _create_variant(product: Product, data: dict) -> ProductVariant:
    """Insert one variant; SKU and barcode are generated unless explicitly given.

    The barcode is allocated OUTSIDE the insert savepoint: a rolled-back insert must not undo the
    counter increment, otherwise every retry would draw the same number again.
    """
    data = {k: v for k, v in data.items() if k not in _VARIANT_FROZEN - {"sku", "barcode"}}
    explicit_sku = data.pop("sku", None) or None
    explicit_barcode = data.pop("barcode", None) or None
    variant = ProductVariant(product=product, **data)
    validate_attributes(variant.attributes)  # also catches falsy non-dicts that skip validators
    sku_base = identifiers.variant_sku(product.product_code, variant.color, variant.size)
    sku_base = sku_base[:SKU_BASE_MAX]
    variant.barcode = explicit_barcode
    variant.sku = explicit_sku or sku_base
    variant.clean_fields()
    sku_taken = barcode_taken = False
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if explicit_sku is None:
            variant.sku = _sku_candidate(sku_base, attempt)
        if explicit_barcode is None and (variant.barcode is None or barcode_taken):
            variant.barcode = allocate_barcode()
        try:
            with transaction.atomic():  # savepoint
                variant.save(force_insert=True)
        except IntegrityError:
            # Classify by re-querying the specific values, never by the error message.
            sku_taken = ProductVariant.objects.filter(sku=variant.sku).exists()
            barcode_taken = ProductVariant.objects.filter(barcode=variant.barcode).exists()
            if sku_taken and explicit_sku is not None:
                raise SkuConflict(f"SKU {variant.sku!r} is already used") from None
            if barcode_taken and explicit_barcode is not None:
                raise BarcodeConflict(f"barcode {variant.barcode!r} is already used") from None
            if not (sku_taken or barcode_taken):
                raise
            continue
        break
    else:
        if sku_taken:
            raise SkuConflict(f"no free SKU for {sku_base!r} after {MAX_ATTEMPTS} tries")
        raise BarcodeConflict(f"no free barcode after {MAX_ATTEMPTS} tries")
    after = _snapshot(variant)
    audit.record("catalog.variant.created", "variant", str(variant.pk), after=after)
    audit.snapshot_revision("variant", str(variant.pk), variant.version, after)
    return variant


def add_variant(product_id, data: dict) -> ProductVariant:
    with transaction.atomic():
        return _create_variant(_get_product(product_id), data)


def update_variant(variant_id, expected_version: int, changes: dict) -> ProductVariant:
    """Compare-and-set update. SKU and barcode are immutable, a SKU is never reused."""
    changes = {k: v for k, v in changes.items() if k not in _VARIANT_FROZEN}
    with transaction.atomic():
        try:
            variant = ProductVariant.objects.get(pk=variant_id)
        except ProductVariant.DoesNotExist:
            raise ApiError(
                "VARIANT_NOT_FOUND", 404, f"variant {variant_id} does not exist"
            ) from None
        before = _snapshot(variant)
        for key, value in changes.items():
            setattr(variant, key, value)
        validate_attributes(variant.attributes)
        variant.clean_fields()
        variant.save_with_version(expected_version)
        after = _snapshot(variant)
        audit.record("catalog.variant.updated", "variant", str(variant.pk), before, after)
        audit.snapshot_revision("variant", str(variant.pk), variant.version, after)
    return variant


# --- media ------------------------------------------------------------------------------------


def add_media(
    product_id,
    *,
    url: str,
    kind: str = ProductMedia.Kind.IMAGE,
    alt_text: str = "",
    is_primary: bool = False,
    sort_order: int = 0,
    variant_id=None,
) -> ProductMedia:
    """Attach media; a new primary demotes the old one in the same transaction."""
    with transaction.atomic():
        product = _get_product(product_id, lock=True)  # serialises primary changes per product
        if variant_id is not None:
            if is_primary:
                raise ValidationError("Variant media cannot be the product's primary media.")
            if not ProductVariant.objects.filter(pk=variant_id, product=product).exists():
                raise ValidationError("The variant does not belong to this product.")
        media = ProductMedia(
            product=product,
            variant_id=variant_id,
            kind=kind,
            url=url,
            alt_text=alt_text,
            is_primary=is_primary,
            sort_order=sort_order,
        )
        media.clean_fields()
        if is_primary:
            _demote_primary(product.pk)
        media.save(force_insert=True)
        audit.record("catalog.media.added", "product_media", str(media.pk), after=_media(media))
    return media


def set_primary_media(media_id) -> ProductMedia:
    with transaction.atomic():
        try:
            media = ProductMedia.objects.get(pk=media_id)
        except ProductMedia.DoesNotExist:
            raise ApiError("MEDIA_NOT_FOUND", 404, f"media {media_id} does not exist") from None
        _get_product(media.product_id, lock=True)
        media.refresh_from_db()
        if media.variant_id is not None:
            raise ValidationError("Variant media cannot be the product's primary media.")
        if not media.is_primary:
            _demote_primary(media.product_id)
            media.is_primary = True
            media.save(update_fields=["is_primary", "updated_at"])
            audit.record(
                "catalog.media.primary_set", "product_media", str(media.pk), after=_media(media)
            )
    return media


def remove_media(media_id) -> None:
    """Hard-delete one media row (media is the only catalog data that may be deleted)."""
    with transaction.atomic():
        try:
            media = ProductMedia.objects.get(pk=media_id)
        except ProductMedia.DoesNotExist:
            raise ApiError("MEDIA_NOT_FOUND", 404, f"media {media_id} does not exist") from None
        _get_product(media.product_id, lock=True)  # serialises with primary changes
        before = _media(media)
        media.delete()
        audit.record("catalog.media.removed", "product_media", str(media_id), before=before)


def _demote_primary(product_id) -> None:
    ProductMedia.objects.filter(
        product_id=product_id, variant__isnull=True, is_primary=True
    ).update(is_primary=False, updated_at=timezone.now())


def _media(media: ProductMedia) -> dict:
    return {f.attname: getattr(media, f.attname) for f in media._meta.concrete_fields}
