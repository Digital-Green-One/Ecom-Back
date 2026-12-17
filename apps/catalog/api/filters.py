"""Query-string parsing for the catalog API: explicit allow-lists, one error for bad input.

Unknown query parameters and malformed values are always `400 INVALID_FILTER`, on every list
endpoint. Staff-only parameters (`include_inactive`, `status`, ...) are 401 for anonymous callers
and 403 for authenticated non-staff, never silently ignored.
"""

import uuid
from collections.abc import Iterable

from drf_spectacular.extensions import OpenApiSerializerFieldExtension
from rest_framework import serializers
from rest_framework.exceptions import NotAuthenticated, PermissionDenied

from apps.catalog import selectors as catalog_selectors
from apps.inventory import contracts as inventory
from apps.kernel.errors import ApiError

PAGINATION_PARAMS = frozenset({"cursor", "page_size"})
STAFF_READ_ROLES = ("manager", "admin", "warehouse", "cashier", "support", "finance")
MAX_LIST_ITEMS = 50


class InvalidFilter(ApiError):
    def __init__(self, detail: str, errors: dict | None = None) -> None:
        super().__init__(
            "INVALID_FILTER", 400, detail, extra={"errors": errors} if errors else None
        )


class CsvField(serializers.Field):
    """`a,b,c` -> list of validated items (empty items dropped, at most 50)."""

    def __init__(self, child: serializers.Field, **kwargs) -> None:
        super().__init__(**kwargs)
        self.child = child

    def to_internal_value(self, data):
        items = [part.strip() for part in str(data).split(",") if part.strip()]
        if len(items) > MAX_LIST_ITEMS:
            raise serializers.ValidationError(f"At most {MAX_LIST_ITEMS} values are allowed.")
        return [self.child.run_validation(item) for item in items]

    def to_representation(self, value):
        return ",".join(str(v) for v in value)


class UuidOrNullField(serializers.Field):
    """A UUID, or the literal `null` (kept as the string "null")."""

    def to_internal_value(self, data):
        if str(data) == "null":
            return "null"
        try:
            return uuid.UUID(str(data))
        except ValueError:
            raise serializers.ValidationError("Must be a UUID or 'null'.") from None

    def to_representation(self, value):
        return str(value)


def parse_query(request, serializer_class: type[serializers.Serializer]) -> dict:
    """Validate `request.query_params` against `serializer_class`; raise `InvalidFilter`."""
    serializer = serializer_class()
    allowed = set(serializer.fields) | PAGINATION_PARAMS
    unknown = sorted(set(request.query_params) - allowed)
    if unknown:
        raise InvalidFilter(f"Unknown filter parameter(s): {', '.join(unknown)}.")
    data = {}
    for key in set(request.query_params) - PAGINATION_PARAMS:
        values = request.query_params.getlist(key)
        data[key] = ",".join(values) if isinstance(serializer.fields[key], CsvField) else values[-1]
    serializer = serializer_class(data=data)
    if not serializer.is_valid():
        errors = {k: [str(e) for e in v] for k, v in serializer.errors.items()}
        raise InvalidFilter("Invalid filter value: " + ", ".join(sorted(errors)) + ".", errors)
    return serializer.validated_data


def is_staff_reader(request) -> bool:
    actor = getattr(request, "actor", None)
    return actor is not None and actor.has_role(*STAFF_READ_ROLES)


def require_staff_params(request, names: Iterable[str]) -> bool:
    """True when the caller is a staff reader; 401/403 if a staff-only parameter was sent."""
    staff = is_staff_reader(request)
    if not staff and any(name in request.query_params for name in names):
        if getattr(request, "actor", None) is None:
            raise NotAuthenticated()
        raise PermissionDenied("This filter is only available to staff.")
    return staff


def in_stock_variant_ids(store_ids: Iterable[uuid.UUID] | None) -> set[uuid.UUID]:
    """Variant ids with available stock in `store_ids` (None = any active store)."""
    return inventory.in_stock_variant_ids(store_ids)


def available_by_product(
    product_ids: Iterable[uuid.UUID], store_ids: Iterable[uuid.UUID] | None
) -> dict[uuid.UUID, int]:
    """Total available units per product (two queries: variant ids, then levels)."""
    by_product = catalog_selectors.variant_ids_by_product(product_ids)
    totals = inventory.get_availability([v for ids in by_product.values() for v in ids], store_ids)
    return {p: sum(totals[v] for v in ids) for p, ids in by_product.items()}


class CsvFieldScheme(OpenApiSerializerFieldExtension):
    target_class = "apps.catalog.api.filters.CsvField"

    def map_serializer_field(self, auto_schema, direction):
        return {"type": "string", "description": "Comma-separated list."}


class UuidOrNullFieldScheme(OpenApiSerializerFieldExtension):
    target_class = "apps.catalog.api.filters.UuidOrNullField"

    def map_serializer_field(self, auto_schema, direction):
        return {"type": "string", "description": "A UUID or the literal `null`."}
