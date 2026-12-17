"""Reads for the catalog module (the API layer never touches `Model.objects`)."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import (
    QuerySet,
)

from apps.catalog.models import (
    Brand,
    Category,
    FabricType,
    ProductVariant,
    Style,
    TaxRate,
)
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
