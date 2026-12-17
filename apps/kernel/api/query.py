"""Strict query-string parsing for module APIs: unknown parameters are `400 INVALID_FILTER`."""

from rest_framework import serializers

from apps.kernel.errors import ApiError

PAGINATION_PARAMS = frozenset({"cursor", "page_size"})


def parse_query(request, serializer_class: type[serializers.Serializer]) -> dict:
    fields = serializer_class().fields
    unknown = sorted(set(request.query_params) - set(fields) - PAGINATION_PARAMS)
    if unknown:
        raise ApiError("INVALID_FILTER", 400, f"Unknown filter parameter(s): {', '.join(unknown)}.")
    data = {
        key: request.query_params.getlist(key)[-1]
        for key in set(request.query_params) - PAGINATION_PARAMS
    }
    serializer = serializer_class(data=data)
    if not serializer.is_valid():
        errors = {k: [str(e) for e in v] for k, v in serializer.errors.items()}
        raise ApiError(
            "INVALID_FILTER",
            400,
            "Invalid filter value: " + ", ".join(sorted(errors)) + ".",
            {"errors": errors},
        )
    return serializer.validated_data
