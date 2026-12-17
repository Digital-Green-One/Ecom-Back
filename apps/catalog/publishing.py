"""Publish and archive rules: the only code allowed to move a product's lifecycle status."""

from django.db import transaction
from django.utils import timezone

from apps.catalog import pricing, services
from apps.catalog.models import Product, ProductVariant
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion
from apps.kernel.outbox import publish_event


class ProductNotPublishable(ApiError):
    def __init__(self, detail: str, variant_ids: list[str]) -> None:
        super().__init__("PRODUCT_NOT_PUBLISHABLE", 409, detail, extra={"variant_ids": variant_ids})


def _locked(product_id, expected_version: int) -> Product:
    product = services._get_product(product_id, lock=True)
    if product.version != expected_version:
        raise StaleVersion(f"Product {product.pk} is not at version {expected_version}")
    return product


def publish_product(product_id, expected_version: int) -> Product:
    """Needs >= 1 active variant, each with a current default-list price."""
    with transaction.atomic():
        product = _locked(product_id, expected_version)
        active = list(ProductVariant.objects.filter(product=product, is_active=True))
        if not active:
            raise ProductNotPublishable("The product has no active variant.", [])
        priced = pricing.current_prices([v.pk for v in active])
        unpriced = sorted(str(v.pk) for v in active if v.pk not in priced)
        if unpriced:
            raise ProductNotPublishable(
                f"{len(unpriced)} active variant(s) have no current price.", unpriced
            )
        product = services.change_product(
            product.pk,
            expected_version,
            {"status": Product.Status.ACTIVE, "archived_at": None},
            action="published",
        )
        publish_event(
            "catalog.product.published",
            1,
            "product",
            product.pk,
            {"product_id": str(product.pk), "slug": product.slug},
        )
    return product


def archive_product(product_id, expected_version: int) -> Product:
    """Archive the product and deactivate every active variant, one revision each."""
    with transaction.atomic():
        product = _locked(product_id, expected_version)
        if product.status == Product.Status.ARCHIVED:
            raise ApiError("PRODUCT_ALREADY_ARCHIVED", 409, f"product {product.pk} is archived")
        for variant in ProductVariant.objects.filter(product=product, is_active=True):
            services.update_variant(variant.pk, variant.version, {"is_active": False})
        product = services.change_product(
            product.pk,
            expected_version,
            {"status": Product.Status.ARCHIVED, "archived_at": timezone.now()},
            action="archived",
        )
        publish_event(
            "catalog.product.archived",
            1,
            "product",
            product.pk,
            {"product_id": str(product.pk), "slug": product.slug},
        )
    return product
