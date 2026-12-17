"""Catalog API views. Reads go through `selectors`, writes through `masters`/`services`/
`pricing`/`publishing`; nothing here touches a model manager."""

import uuid

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import SAFE_METHODS, AllowAny
from rest_framework.response import Response

from apps.catalog import masters, selectors
from apps.catalog.api import filters, serializers
from apps.catalog.api.pagination import CatalogCursorPagination
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.permissions import RolePermission

WRITERS = RolePermission.for_roles("manager", "admin")
BARCODE_READERS = RolePermission.for_roles("manager", "admin", "warehouse", "cashier")
STAFF_READERS = RolePermission.for_roles(*filters.STAFF_READ_ROLES)

PROBLEM = {"$ref": "#/components/schemas/Problem"}
IF_MATCH = OpenApiParameter(
    "If-Match",
    OpenApiTypes.STR,
    OpenApiParameter.HEADER,
    required=True,
    description='The `version` being edited, e.g. `"3"`. 428 if absent, 412 if stale.',
)
ETAG = OpenApiParameter(
    "ETag", OpenApiTypes.STR, OpenApiParameter.HEADER, response=True, description="Quoted version."
)
IDEMPOTENCY_KEY = OpenApiParameter(
    "Idempotency-Key",
    OpenApiTypes.STR,
    OpenApiParameter.HEADER,
    required=True,
    description="Printable ASCII, at most 128 characters. A replay returns the first response.",
)
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER or IDEMPOTENCY_KEY_REQUIRED",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND (or PRODUCT_NOT_FOUND, VARIANT_NOT_FOUND, MEDIA_NOT_FOUND, BARCODE_NOT_FOUND)",
    409: "A conflict: PRODUCT_NOT_PUBLISHABLE, PRICE_CONFLICT, SKU_CONFLICT, BARCODE_CONFLICT, ...",
    412: "VERSION_CONFLICT",
    428: "IF_MATCH_REQUIRED",
}


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


def versioned(data, version: int, http_status: int = status.HTTP_200_OK) -> Response:
    return Response(data, status=http_status, headers={"ETag": etag(version)})


class CatalogView(GenericAPIView):
    """Public reads, manager/admin writes; subclasses override `write_permission`."""

    pagination_class = CatalogCursorPagination
    write_permission = WRITERS

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [AllowAny()]
        return [self.write_permission()]


class StaffWriteView(GenericAPIView):
    permission_classes = [WRITERS]
    pagination_class = None


# --- masters ----------------------------------------------------------------------------------


def build_master_views(spec: selectors.MasterSpec):
    serializer_class, query_class = serializers.MASTER_SERIALIZERS[spec.key]
    name = spec.model.__name__

    def staff_flags(request, params) -> tuple[bool, bool]:
        staff = filters.require_staff_params(request, ("include_inactive", "is_active"))
        wants_inactive = params.get("include_inactive", False) or "is_active" in params
        return staff, staff and wants_inactive

    class ListCreate(CatalogView):
        pass

    class Detail(CatalogView):
        pagination_class = None

    class Deactivate(StaffWriteView):
        pass

    ListCreate.__name__ = f"{name}ListCreateView"
    Detail.__name__ = f"{name}DetailView"
    Deactivate.__name__ = f"{name}DeactivateView"
    for view in (ListCreate, Detail, Deactivate):
        view.serializer_class = serializer_class
        view.__qualname__ = view.__name__

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_list",
        summary=f"List {spec.key}",
        description="Public callers see active rows only; staff may pass `include_inactive`.",
        parameters=[query_class],
        responses={200: serializer_class(many=True), **problems(400, 401, 403)},
    )
    def list_(self, request):
        params = filters.parse_query(request, query_class)
        _, include_inactive = staff_flags(request, params)
        parent = params.get("parent")
        self.resolved_ordering = (params.get("ordering", spec.orderings[0]),)
        queryset = selectors.list_masters(
            spec,
            include_inactive=include_inactive,
            is_active=params.get("is_active"),
            search=params.get("search", ""),
            parent_id=parent if isinstance(parent, uuid.UUID) else None,
            roots_only=parent == "null",
        )
        page = self.paginate_queryset(queryset)
        return self.get_paginated_response(serializer_class(page, many=True).data)

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_create",
        summary=f"Create a {spec.entity_type}",
        request=serializer_class,
        responses={201: serializer_class, **problems(400, 401, 403)},
        parameters=[ETAG],
    )
    def create(self, request):
        serializer = serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        obj = masters.create_master(
            spec.model, dict(serializer.validated_data), entity_type=spec.entity_type
        )
        return versioned(serializer_class(obj).data, obj.version, status.HTTP_201_CREATED)

    ListCreate.get = list_
    ListCreate.post = create

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_retrieve",
        summary=f"Get a {spec.entity_type}",
        responses={200: serializer_class, **problems(404)},
        parameters=[ETAG],
    )
    def retrieve(self, request, pk):
        staff = filters.is_staff_reader(request)
        obj = selectors.get_master(spec, pk, include_inactive=staff)
        return versioned(serializer_class(obj).data, obj.version)

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_update",
        summary=f"Edit a {spec.entity_type} (partial)",
        request=serializer_class,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializer_class, **problems(400, 401, 403, 404, 412, 428)},
    )
    def partial_update(self, request, pk):
        version = require_if_match(request)
        serializer = serializer_class(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        obj = selectors.get_master(spec, pk, include_inactive=True)
        obj = masters.update_master(
            obj, version, dict(serializer.validated_data), entity_type=spec.entity_type
        )
        return versioned(serializer_class(obj).data, obj.version)

    Detail.get = retrieve
    Detail.patch = partial_update

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_deactivate",
        summary=f"Deactivate a {spec.entity_type} (masters are never deleted)",
        request=None,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializer_class, **problems(401, 403, 404, 412, 428)},
    )
    def deactivate(self, request, pk):
        version = require_if_match(request)
        obj = selectors.get_master(spec, pk, include_inactive=True)
        obj = masters.deactivate_master(obj, version, entity_type=spec.entity_type)
        return versioned(serializer_class(obj).data, obj.version)

    Deactivate.post = deactivate
    return ListCreate, Detail, Deactivate
