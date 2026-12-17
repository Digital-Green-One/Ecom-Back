"""Query-string parsing for the inventory API: explicit allow-lists, `400 INVALID_FILTER`."""

from drf_spectacular.extensions import OpenApiSerializerFieldExtension
from rest_framework import serializers

from apps.kernel.errors import ApiError

PAGINATION_PARAMS = frozenset({"cursor", "page_size"})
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


def parse_query(request, serializer_class: type[serializers.Serializer]) -> dict:
    serializer = serializer_class()
    unknown = sorted(set(request.query_params) - set(serializer.fields) - PAGINATION_PARAMS)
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


class CsvFieldScheme(OpenApiSerializerFieldExtension):
    target_class = "apps.inventory.api.filters.CsvField"

    def map_serializer_field(self, auto_schema, direction):
        return {"type": "string", "description": "Comma-separated list."}
