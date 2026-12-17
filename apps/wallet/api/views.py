"""Wallet API. Customers read their own balance/statement; staff (admin/manager/finance/support)
may read any user's with `?user_id=`; only admin/finance may adjust (idempotent, audited)."""

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.money import Money
from apps.wallet import contracts, selectors, services
from apps.wallet.api import serializers

READERS = RolePermission.for_roles("customer", *selectors.STAFF_ROLES)
ADJUSTERS = RolePermission.for_roles("admin", "finance")
PROBLEM = {"$ref": "#/components/schemas/Problem"}
IDEMPOTENCY_KEY = OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True)
CODES = {
    400: "VALIDATION_ERROR, INVALID_AMOUNT, REASON_REQUIRED, IDEMPOTENCY_KEY_REQUIRED",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    409: "INSUFFICIENT_WALLET_BALANCE, IDEMPOTENCY_CONFLICT",
}


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


class BalanceView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = None
    serializer_class = serializers.BalanceSerializer

    @extend_schema(
        operation_id="wallet_balance",
        summary="Wallet balance (own; staff may pass user_id)",
        parameters=[serializers.UserQuerySerializer],
        responses={200: serializers.BalanceSerializer, **problems(400, 401, 403)},
    )
    def get(self, request):
        params = parse_query(request, serializers.UserQuerySerializer)
        user_id = selectors.target_user(request.actor, params.get("user_id"))
        info = contracts.balance(user_id)
        return Response(serializers.BalanceSerializer({"user_id": user_id, **vars(info)}).data)


class StatementView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = DefaultCursorPagination
    serializer_class = serializers.EntrySerializer

    @extend_schema(
        operation_id="wallet_entries_list",
        summary="Wallet statement, newest first (own; staff may pass user_id)",
        parameters=[serializers.UserQuerySerializer],
        responses={200: serializers.EntrySerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = parse_query(request, serializers.UserQuerySerializer)
        user_id = selectors.target_user(request.actor, params.get("user_id"))
        rows = self.paginate_queryset(selectors.statement(user_id))
        return self.get_paginated_response(serializers.EntrySerializer(rows, many=True).data)


class AdjustmentView(IdempotentMixin, GenericAPIView):
    permission_classes = [ADJUSTERS]
    pagination_class = None
    serializer_class = serializers.EntrySerializer

    @extend_schema(
        operation_id="wallet_adjust",
        summary="Staff manual adjustment with a mandatory reason (idempotent, audited)",
        request=serializers.AdjustmentSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.EntrySerializer, **problems(400, 401, 403, 409)},
    )
    def handle_idempotent(self, request):
        data = serializers.AdjustmentSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        entry = services.adjust(
            request.actor,
            v["user_id"],
            v["kind"],
            Money.of(v["amount"]),
            v["reason"],
            request.headers["Idempotency-Key"].strip(),
        )
        return Response(serializers.EntrySerializer(entry).data, status=status.HTTP_201_CREATED)
