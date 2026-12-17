"""Promotions admin API (staff only): admin/manager write, finance/support read."""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.promotions import selectors, services
from apps.promotions.api import serializers

READERS = RolePermission.for_roles(*selectors.READ_ROLES)
WRITERS = RolePermission.for_roles(*selectors.WRITE_ROLES)
PROBLEM = {"$ref": "#/components/schemas/Problem"}
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "PROMOTION_NOT_FOUND",
    409: "PROMOTION_CODE_TAKEN, PROMOTION_IN_USE",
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


def promotion_response(promotion, http_status=status.HTTP_200_OK) -> Response:
    data = serializers.PromotionSerializer(promotion).data
    return Response(data, status=http_status, headers={"ETag": etag(promotion.version)})


class PromotionListView(GenericAPIView):
    serializer_class = serializers.PromotionSerializer
    pagination_class = DefaultCursorPagination

    def get_permissions(self):
        return [READERS()] if self.request.method in SAFE_METHODS else [WRITERS()]

    @extend_schema(
        operation_id="promotions_list",
        summary="List promotions and coupons (staff)",
        parameters=[serializers.PromotionQuerySerializer],
        responses={200: serializers.PromotionSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = parse_query(request, serializers.PromotionQuerySerializer)
        queryset = selectors.list_promotions(
            is_active=params.get("is_active"), search=params.get("search", "")
        )
        rows = self.paginate_queryset(queryset)
        return self.get_paginated_response(serializers.PromotionSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="promotions_create",
        summary="Create a promotion or coupon (manager/admin)",
        request=serializers.PromotionSerializer,
        responses={201: serializers.PromotionSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        serializer = serializers.PromotionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        promotion = services.create_promotion(dict(serializer.validated_data))
        return promotion_response(promotion, status.HTTP_201_CREATED)


class PromotionDetailView(GenericAPIView):
    serializer_class = serializers.PromotionSerializer
    pagination_class = None

    def get_permissions(self):
        return [READERS()] if self.request.method in SAFE_METHODS else [WRITERS()]

    @extend_schema(
        operation_id="promotions_retrieve",
        summary="Get a promotion",
        parameters=[ETAG],
        responses={200: serializers.PromotionSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return promotion_response(selectors.get_promotion(pk))

    @extend_schema(
        operation_id="promotions_update",
        summary="Edit a promotion (partial; manager/admin)",
        request=serializers.PromotionSerializer,
        parameters=[IF_MATCH, ETAG],
        responses={
            200: serializers.PromotionSerializer,
            **problems(400, 401, 403, 404, 409, 412, 428),
        },
    )
    def patch(self, request, pk):
        version = require_if_match(request)
        serializer = serializers.PromotionSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        promotion = selectors.get_promotion(pk)
        promotion = services.update_promotion(promotion, version, dict(serializer.validated_data))
        return promotion_response(promotion)

    @extend_schema(
        operation_id="promotions_delete",
        summary="Delete a never-redeemed promotion (manager/admin)",
        responses={204: OpenApiResponse(description="Deleted."), **problems(401, 403, 404, 409)},
    )
    def delete(self, request, pk):
        services.delete_promotion(selectors.get_promotion(pk))
        return Response(status=status.HTTP_204_NO_CONTENT)
