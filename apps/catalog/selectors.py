"""Reads for the catalog module."""

import uuid
from collections.abc import Iterable

from django.db.models import QuerySet

from apps.catalog.models import ProductVariant
from apps.kernel.models import VersionedModel


def list_active(model: type[VersionedModel]) -> QuerySet:
    """Active rows of a master model, ordered for display where the model has an order."""
    ordering = [f for f in ("display_order", "name") if f in {x.name for x in model._meta.fields}]
    return model.objects.filter(is_active=True).order_by(*ordering, "id")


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
