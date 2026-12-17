"""Fulfillment API. Staff manage shipments by role and store; customers read their own tracking
(404 outside scope). Courier webhooks authenticate by shared secret, not by user."""

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.fulfillment import selectors, services, webhooks
from apps.fulfillment.api import serializers
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError

READERS = RolePermission.for_roles(*selectors.READ_ROLES)
SHIPPERS = RolePermission.for_roles("admin", "manager", "warehouse")
FINANCE = RolePermission.for_roles("admin", "manager", "finance")
PROBLEM = {"$ref": "#/components/schemas/Problem"}
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER",
    401: "UNAUTHENTICATED, WEBHOOK_UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "SHIPMENT_NOT_FOUND, ORDER_NOT_FOUND, COURIER_NOT_FOUND",
    409: "ORDER_NOT_PACKED, SHIPMENT_EXISTS, SHIPMENT_NOT_MANUAL, COD_REMITTANCE_EXCEEDS_COLLECTED",
    502: "COURIER_ERROR",
    503: "COURIER_NOT_CONFIGURED",
}


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


def one(pk, actor):
    return serializers.ShipmentSerializer(selectors.get_shipment(actor, pk)).data


class ShipmentListView(GenericAPIView):
    pagination_class = DefaultCursorPagination
    serializer_class = serializers.ShipmentSerializer

    def get_permissions(self):
        return [(SHIPPERS if self.request.method == "POST" else READERS)()]

    @extend_schema(
        operation_id="shipments_list",
        summary="List shipments (customers: their own tracking; warehouse: own stores)",
        parameters=[serializers.ShipmentQuerySerializer],
        responses={200: serializers.ShipmentSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = parse_query(request, serializers.ShipmentQuerySerializer)
        rows = self.paginate_queryset(
            selectors.list_shipments(
                request.actor, order_id=params.get("order_id"), status=params.get("status")
            )
        )
        return self.get_paginated_response(serializers.ShipmentSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="shipments_create",
        summary="Ship a packed order with Steadfast, Pathao or manually",
        request=serializers.ShipmentCreateSerializer,
        responses={
            201: serializers.ShipmentSerializer,
            **problems(400, 401, 403, 404, 409, 502, 503),
        },
    )
    def post(self, request):
        data = serializers.ShipmentCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        shipment = services.create_shipment(
            request.actor,
            values["order_id"],
            values["courier"],
            tracking_code=values["tracking_code"],
            note=values["note"],
        )
        return Response(one(shipment.pk, request.actor), status=status.HTTP_201_CREATED)


class ShipmentDetailView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = None
    serializer_class = serializers.ShipmentSerializer

    @extend_schema(
        operation_id="shipments_retrieve",
        summary="Get a shipment with its tracking history (404 outside your scope)",
        responses={200: serializers.ShipmentSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return Response(one(pk, request.actor))


class ShipmentStatusView(GenericAPIView):
    permission_classes = [SHIPPERS]
    pagination_class = None
    serializer_class = serializers.ShipmentSerializer

    @extend_schema(
        operation_id="shipments_set_status",
        summary="Update a manual shipment's status (courier shipments follow the courier)",
        request=serializers.ManualStatusSerializer,
        responses={200: serializers.ShipmentSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        data = serializers.ManualStatusSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        shipment = selectors.get_shipment(request.actor, pk)
        services.staff_update_status(
            request.actor, shipment, data.validated_data["status"], data.validated_data["note"]
        )
        return Response(one(pk, request.actor))


class ShipmentRemittanceView(GenericAPIView):
    permission_classes = [FINANCE]
    pagination_class = None
    serializer_class = serializers.ShipmentSerializer

    @extend_schema(
        operation_id="shipments_record_remittance",
        summary="Record COD cash the courier paid out to the shop",
        request=serializers.RemittanceSerializer,
        responses={200: serializers.ShipmentSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        data = serializers.RemittanceSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        shipment = selectors.get_shipment(request.actor, pk)
        services.record_remittance(
            shipment.pk, data.validated_data["amount"], data.validated_data["note"]
        )
        return Response(one(pk, request.actor))


class CourierWebhookView(GenericAPIView):
    """Courier status callbacks. Secret in a header; replays are acknowledged and ignored."""

    permission_classes = [AllowAny]
    authentication_classes: list = []
    pagination_class = None
    serializer_class = serializers.WebhookAckSerializer

    @extend_schema(
        operation_id="courier_webhook",
        summary="Receive a courier status webhook (shared-secret authenticated, idempotent)",
        request={"application/json": {"type": "object"}},
        responses={200: serializers.WebhookAckSerializer, **problems(400, 401, 404)},
    )
    def post(self, request, courier):
        if not courier:
            raise ApiError("COURIER_NOT_FOUND", 404, "Unknown courier.")
        return Response(webhooks.handle(courier, request.headers, request.body))
