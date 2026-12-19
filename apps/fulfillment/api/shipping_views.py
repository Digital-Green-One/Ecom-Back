"""Shipping zones and delivery quotes. The quote and pickup list are public (checkout shows them
before login); zones and pickup points are managed by admin/manager and readable by finance and
support."""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import SAFE_METHODS, AllowAny
from rest_framework.response import Response

from apps.fulfillment import rates, selectors, zones
from apps.fulfillment.api import shipping_serializers as serializers
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError

READERS = RolePermission.for_roles("admin", "manager", "finance", "support")
WRITERS = RolePermission.for_roles("admin", "manager")
PROBLEM = {"$ref": "#/components/schemas/Problem"}
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "SHIPPING_ZONE_NOT_FOUND, PICKUP_POINT_NOT_FOUND",
    409: "NAME_TAKEN, DEFAULT_ZONE_EXISTS",
    412: "VERSION_CONFLICT",
    428: "IF_MATCH_REQUIRED",
}
IF_MATCH = OpenApiParameter(
    "If-Match", OpenApiTypes.STR, OpenApiParameter.HEADER, required=True,
    description='The `version` being edited, e.g. `"3"`. 428 if absent, 412 if stale.',
)  # fmt: skip
ETAG = OpenApiParameter(
    "ETag", OpenApiTypes.STR, OpenApiParameter.HEADER, response=True, description="Quoted version."
)


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


def _row_response(serializer_class, row, http_status=status.HTTP_200_OK) -> Response:
    return Response(
        serializer_class(row).data, status=http_status, headers={"ETag": etag(row.version)}
    )


def _quote_payload(values: dict) -> dict:
    quote = rates.quote_delivery(
        values["district"], values["subtotal"], values["weight_kg"], values["free_delivery"]
    )
    return {
        "zone": quote.zone,
        "options": [
            {"method": o.method, "available": o.available, "fee": o.fee, "free": o.free}
            for o in quote.options
        ],
        "pickup_points": [
            {"id": p.id, "name": p.name, "address": p.address, "phone": p.phone}
            for p in rates.pickup_points()
        ],
    }


class QuoteView(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    pagination_class = None
    serializer_class = serializers.QuoteSerializer

    @extend_schema(
        operation_id="shipping_quote",
        summary="Delivery fee for each method by district, order total and weight",
        parameters=[serializers.QuoteRequestSerializer],
        responses={200: serializers.QuoteSerializer, **problems(400)},
    )
    def get(self, request):
        values = parse_query(request, serializers.QuoteRequestSerializer)
        return Response(serializers.QuoteSerializer(_quote_payload(values)).data)

    @extend_schema(
        operation_id="shipping_quote_post",
        summary="Same as GET, with a JSON body",
        request=serializers.QuoteRequestSerializer,
        responses={200: serializers.QuoteSerializer, **problems(400)},
    )
    def post(self, request):
        body = serializers.QuoteRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        return Response(serializers.QuoteSerializer(_quote_payload(body.validated_data)).data)


class PickupPointsView(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    pagination_class = None
    serializer_class = serializers.PublicPickupPointSerializer

    @extend_schema(
        operation_id="shipping_pickup_points",
        summary="Active pickup points where orders can be collected",
        responses={200: serializers.PublicPickupPointSerializer(many=True)},
    )
    def get(self, request):
        rows = selectors.list_points(active_only=True)
        return Response(serializers.PublicPickupPointSerializer(rows, many=True).data)


class ZoneListView(GenericAPIView):
    serializer_class = serializers.ZoneSerializer
    pagination_class = DefaultCursorPagination

    def get_permissions(self):
        return [(READERS if self.request.method in SAFE_METHODS else WRITERS)()]

    @extend_schema(
        operation_id="shipping_zones_list",
        summary="List shipping zones (staff)",
        responses={200: serializers.ZoneSerializer(many=True), **problems(401, 403)},
    )
    def get(self, request):
        rows = self.paginate_queryset(selectors.list_zones())
        return self.get_paginated_response(serializers.ZoneSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="shipping_zones_create",
        summary="Create a shipping zone (manager/admin)",
        request=serializers.ZoneSerializer,
        responses={201: serializers.ZoneSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        data = serializers.ZoneSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        zone = zones.create_zone(dict(data.validated_data))
        return _row_response(serializers.ZoneSerializer, zone, status.HTTP_201_CREATED)


class ZoneDetailView(GenericAPIView):
    serializer_class = serializers.ZoneSerializer
    pagination_class = None

    def get_permissions(self):
        return [(READERS if self.request.method in SAFE_METHODS else WRITERS)()]

    @extend_schema(
        operation_id="shipping_zones_retrieve",
        summary="Get a shipping zone (staff)",
        parameters=[ETAG],
        responses={200: serializers.ZoneSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return _row_response(serializers.ZoneSerializer, selectors.get_zone(pk))

    @extend_schema(
        operation_id="shipping_zones_update",
        summary="Edit a shipping zone (partial; manager/admin)",
        request=serializers.ZoneSerializer,
        parameters=[IF_MATCH, ETAG],
        responses={
            200: serializers.ZoneSerializer,
            **problems(400, 401, 403, 404, 409, 412, 428),
        },
    )
    def patch(self, request, pk):
        version = require_if_match(request)
        data = serializers.ZoneSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        if not data.validated_data:
            raise ApiError("VALIDATION_ERROR", 400, "Nothing to change.")
        zone = zones.update_zone(selectors.get_zone(pk), version, dict(data.validated_data))
        return _row_response(serializers.ZoneSerializer, zone)

    @extend_schema(
        operation_id="shipping_zones_delete",
        summary="Delete a shipping zone (manager/admin); placed orders keep their fee",
        responses={204: OpenApiResponse(description="Deleted."), **problems(401, 403, 404)},
    )
    def delete(self, request, pk):
        zones.delete_zone(selectors.get_zone(pk))
        return Response(status=status.HTTP_204_NO_CONTENT)


class PickupAdminListView(GenericAPIView):
    serializer_class = serializers.PickupPointSerializer
    pagination_class = DefaultCursorPagination

    def get_permissions(self):
        return [(READERS if self.request.method in SAFE_METHODS else WRITERS)()]

    @extend_schema(
        operation_id="pickup_points_list",
        summary="List pickup points, including inactive ones (staff)",
        responses={200: serializers.PickupPointSerializer(many=True), **problems(401, 403)},
    )
    def get(self, request):
        rows = self.paginate_queryset(selectors.list_points())
        return self.get_paginated_response(serializers.PickupPointSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="pickup_points_create",
        summary="Create a pickup point (manager/admin)",
        request=serializers.PickupPointSerializer,
        responses={201: serializers.PickupPointSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        data = serializers.PickupPointSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        point = zones.create_point(dict(data.validated_data))
        return _row_response(serializers.PickupPointSerializer, point, status.HTTP_201_CREATED)


class PickupAdminDetailView(GenericAPIView):
    serializer_class = serializers.PickupPointSerializer
    pagination_class = None

    def get_permissions(self):
        return [(READERS if self.request.method in SAFE_METHODS else WRITERS)()]

    @extend_schema(
        operation_id="pickup_points_retrieve",
        summary="Get a pickup point (staff)",
        parameters=[ETAG],
        responses={200: serializers.PickupPointSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return _row_response(serializers.PickupPointSerializer, selectors.get_point(pk))

    @extend_schema(
        operation_id="pickup_points_update",
        summary="Edit a pickup point (partial; manager/admin)",
        request=serializers.PickupPointSerializer,
        parameters=[IF_MATCH, ETAG],
        responses={
            200: serializers.PickupPointSerializer,
            **problems(400, 401, 403, 404, 409, 412, 428),
        },
    )
    def patch(self, request, pk):
        version = require_if_match(request)
        data = serializers.PickupPointSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        if not data.validated_data:
            raise ApiError("VALIDATION_ERROR", 400, "Nothing to change.")
        point = zones.update_point(selectors.get_point(pk), version, dict(data.validated_data))
        return _row_response(serializers.PickupPointSerializer, point)

    @extend_schema(
        operation_id="pickup_points_delete",
        summary="Delete a pickup point (manager/admin); placed orders keep its address",
        responses={204: OpenApiResponse(description="Deleted."), **problems(401, 403, 404)},
    )
    def delete(self, request, pk):
        zones.delete_point(selectors.get_point(pk))
        return Response(status=status.HTTP_204_NO_CONTENT)
