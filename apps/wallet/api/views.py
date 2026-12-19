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
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.wallet import contracts, selectors, services
from apps.wallet.api import serializers

READERS = RolePermission.for_roles("customer", *selectors.STAFF_ROLES)
ADJUSTERS = RolePermission.for_roles("admin", "finance")
OVERVIEW = RolePermission.for_roles("admin", "manager", "finance")
CUSTOMERS = RolePermission.for_roles("customer")
PROBLEM = {"$ref": "#/components/schemas/Problem"}
IDEMPOTENCY_KEY = OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True)
CODES = {
    400: "VALIDATION_ERROR, INVALID_AMOUNT, REASON_REQUIRED, IDEMPOTENCY_KEY_REQUIRED, "
    "TOPUP_AMOUNT_OUT_OF_RANGE",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "WALLET_ENTRY_NOT_FOUND, TOPUP_NOT_FOUND",
    409: "INSUFFICIENT_WALLET_BALANCE, IDEMPOTENCY_CONFLICT, TOPUP_NOT_PENDING, "
    "TOPUP_REFERENCE_USED, TOPUP_TOO_MANY_PENDING",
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


class EntryDetailView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = None
    serializer_class = serializers.EntryDetailSerializer

    @extend_schema(
        operation_id="wallet_entry_get",
        summary="One ledger entry (own; staff: any)",
        responses={200: serializers.EntryDetailSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, entry_id):
        row = selectors.entry(request.actor, entry_id)
        if row is None:
            raise ApiError("WALLET_ENTRY_NOT_FOUND", 404, "Wallet entry not found.")
        data = {**vars(row), "user_id": row.wallet.user_id}
        return Response(serializers.EntryDetailSerializer(data).data)


class AccountsPagination(DefaultCursorPagination):
    ordering = ("-balance", "-id")


class AccountsView(GenericAPIView):
    permission_classes = [OVERVIEW]
    pagination_class = AccountsPagination
    serializer_class = serializers.WalletAccountSerializer

    @extend_schema(
        operation_id="wallet_accounts_list",
        summary="All customer wallets with balances, largest first (admin, manager, finance)",
        parameters=[serializers.AccountQuerySerializer],
        responses={200: serializers.WalletAccountSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        p = parse_query(request, serializers.AccountQuerySerializer)
        qs = selectors.accounts(p.get("min_balance"), p.get("has_held", False), p.get("user_id"))
        rows = self.paginate_queryset(qs)
        data = [{**vars(w), "available": w.balance - w.held} for w in rows]
        return self.get_paginated_response(
            serializers.WalletAccountSerializer(data, many=True).data
        )


def _topup(actor, request_id):
    row = selectors.topup(actor, request_id)
    if row is None:
        raise ApiError("TOPUP_NOT_FOUND", 404, "Top-up request not found.")
    return row


class TopUpsView(IdempotentMixin, GenericAPIView):
    permission_classes = [READERS]
    serializer_class = serializers.TopUpSerializer

    @extend_schema(
        operation_id="wallet_topups_list",
        summary="Top-up requests, newest first (own; staff: all)",
        parameters=[serializers.TopUpQuerySerializer],
        responses={200: serializers.TopUpSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        p = parse_query(request, serializers.TopUpQuerySerializer)
        rows = self.paginate_queryset(
            selectors.topups(request.actor, p.get("status"), p.get("user_id"))
        )
        return self.get_paginated_response(serializers.TopUpSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="wallet_topups_create",
        summary="Report a manual payment for staff review (customers; idempotent)",
        request=serializers.TopUpCreateSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.TopUpSerializer, **problems(400, 401, 403, 409)},
    )
    def handle_idempotent(self, request):
        if not CUSTOMERS().has_permission(request, self):
            raise ApiError("FORBIDDEN", 403, "Only customers can request a top-up.")
        s = serializers.TopUpCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        row = services.submit_topup(
            request.actor,
            Money.of(v["amount"]),
            v["method"],
            v["reference"],
            v["proof_url"],
            v["note"],
        )
        return Response(serializers.TopUpSerializer(row).data, status=status.HTTP_201_CREATED)


class TopUpDetailView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = None
    serializer_class = serializers.TopUpSerializer

    @extend_schema(
        operation_id="wallet_topups_get",
        summary="One top-up request (own; staff: any)",
        responses={200: serializers.TopUpSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, request_id):
        return Response(serializers.TopUpSerializer(_topup(request.actor, request_id)).data)


class TopUpApproveView(IdempotentMixin, GenericAPIView):
    permission_classes = [ADJUSTERS]
    pagination_class = None
    serializer_class = serializers.TopUpSerializer

    @extend_schema(
        operation_id="wallet_topups_approve",
        summary="Approve a top-up: credits the wallet once through the ledger (admin, finance)",
        request=serializers.TopUpApproveSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.TopUpSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def handle_idempotent(self, request):
        s = serializers.TopUpApproveSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        row = services.approve_topup(
            request.actor,
            self.kwargs["request_id"],
            Money.of(v["approved_amount"]) if v["approved_amount"] is not None else None,
            v["note"],
        )
        return Response(serializers.TopUpSerializer(row).data)


class TopUpRejectView(IdempotentMixin, GenericAPIView):
    permission_classes = [ADJUSTERS]
    pagination_class = None
    serializer_class = serializers.TopUpSerializer

    @extend_schema(
        operation_id="wallet_topups_reject",
        summary="Reject a top-up with a reason (admin, finance)",
        request=serializers.TopUpRejectSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.TopUpSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def handle_idempotent(self, request):
        s = serializers.TopUpRejectSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = services.reject_topup(
            request.actor, self.kwargs["request_id"], s.validated_data["reason"]
        )
        return Response(serializers.TopUpSerializer(row).data)


class TopUpCancelView(IdempotentMixin, GenericAPIView):
    permission_classes = [CUSTOMERS]
    pagination_class = None
    serializer_class = serializers.TopUpSerializer

    @extend_schema(
        operation_id="wallet_topups_cancel",
        summary="Withdraw my own pending top-up request",
        request=None,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.TopUpSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def handle_idempotent(self, request):
        row = services.cancel_topup(request.actor, self.kwargs["request_id"])
        return Response(serializers.TopUpSerializer(row).data)
