"""Public surface of the catalog module: functions returning frozen dataclasses, never models.

Other modules (inventory, ordering, importer) import only from here.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from apps.catalog import pricing, selectors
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


def variant_ids_for_products(
    product_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Variant ids per product (products without variants are omitted)."""
    return selectors.variant_ids_by_product(product_ids)
