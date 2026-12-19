"""Payments API. Customers initiate and read their own payments; staff read all, admin/finance
refund (idempotent). Webhook/IPN/return endpoints are public but authenticate the gateway's
statement themselves (Stripe signature; SSLCommerz re-query) and acknowledge replays."""

from urllib.parse import urlencode

from django.http import HttpResponseRedirect
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.payments import selectors, services, webhooks
from apps.payments.api import serializers

READERS = RolePermission.for_roles("customer", *selectors.STAFF_ROLES)
REFUNDERS = RolePermission.for_roles(*selectors.REFUND_ROLES)
PROBLEM = {"$ref": "#/components/schemas/Problem"}
IDEMPOTENCY_KEY = OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True)
CODES = {
    400: "VALIDATION_ERROR, GATEWAY_UNSUPPORTED, IDEMPOTENCY_KEY_REQUIRED, INVALID_AMOUNT, "
    "TOPUP_AMOUNT_OUT_OF_RANGE",
    401: "UNAUTHENTICATED, WEBHOOK_UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "ORDER_NOT_FOUND, PAYMENT_NOT_FOUND",
    409: "ORDER_NOT_ONLINE, ORDER_NOT_PAYABLE, NOTHING_TO_PAY, ALREADY_PAID, PAYMENT_NOT_CAPTURED, "
    "PAYMENT_NOT_REFUNDABLE, REFUND_EXCEEDS_PAYMENT, WALLET_REFUND_UNAVAILABLE, "
    "IDEMPOTENCY_CONFLICT",
    502: "GATEWAY_ERROR",
    503: "GATEWAY_NOT_CONFIGURED",
}


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


def one(actor, payment_id):
    payment = selectors.one(actor, payment_id)
    if payment is None:
        raise ApiError("PAYMENT_NOT_FOUND", 404, "Payment not found.")
    return payment


class InitiateView(GenericAPIView):
    """Signed-in owner, or a guest naming the order's phone."""

    permission_classes = [AllowAny]
    pagination_class = None
    serializer_class = serializers.PaymentAttemptSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "payments"

    @extend_schema(
        operation_id="payments_initiate",
        summary="Start an online payment for a pending online order; returns the gateway redirect",
        request=serializers.InitiateSerializer,
        responses={201: serializers.PaymentAttemptSerializer, **problems(400, 404, 409, 502, 503)},
    )
    def post(self, request, order_id):
        data = serializers.InitiateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        attempt = services.initiate(
            getattr(request, "actor", None),
            order_id,
            data.validated_data["gateway"],
            data.validated_data["phone"],
        )
        return Response(
            serializers.PaymentAttemptSerializer(attempt).data, status=status.HTTP_201_CREATED
        )


class TopUpInitiateView(IdempotentMixin, GenericAPIView):
    """Signed-in customers only. The wallet is credited by the verified gateway outcome."""

    permission_classes = [RolePermission.for_roles("customer")]
    pagination_class = None
    serializer_class = serializers.PaymentAttemptSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "payments"

    @extend_schema(
        operation_id="payments_wallet_topup_initiate",
        summary="Start an online wallet top-up; returns the gateway redirect (idempotent)",
        request=serializers.TopUpInitiateSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.PaymentAttemptSerializer, **problems(400, 401, 403, 502, 503)},
    )
    def handle_idempotent(self, request):
        data = serializers.TopUpInitiateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        attempt = services.initiate_topup(
            request.actor, data.validated_data["gateway"], Money.of(data.validated_data["amount"])
        )
        return Response(
            serializers.PaymentAttemptSerializer(attempt).data, status=status.HTTP_201_CREATED
        )


class PaymentListView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = DefaultCursorPagination
    serializer_class = serializers.PaymentSerializer

    @extend_schema(
        operation_id="payments_list",
        summary="List payments (customers: their own; staff: all)",
        parameters=[serializers.PaymentQuerySerializer],
        responses={200: serializers.PaymentSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = parse_query(request, serializers.PaymentQuerySerializer)
        qs = selectors.visible(request.actor)
        if "status" in params:
            qs = qs.filter(status=params["status"])
        if "gateway" in params:
            qs = qs.filter(gateway=params["gateway"])
        if "order_id" in params:
            qs = qs.filter(order_id=params["order_id"])
        if "purpose" in params:
            qs = qs.filter(purpose=params["purpose"])
        rows = self.paginate_queryset(qs)
        return self.get_paginated_response(serializers.PaymentSerializer(rows, many=True).data)


class PaymentDetailView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = None
    serializer_class = serializers.PaymentDetailSerializer

    @extend_schema(
        operation_id="payments_get",
        summary="One payment with attempts, status history and refunds",
        responses={200: serializers.PaymentDetailSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, payment_id):
        return Response(serializers.PaymentDetailSerializer(one(request.actor, payment_id)).data)


class RefundView(IdempotentMixin, GenericAPIView):
    permission_classes = [REFUNDERS]
    pagination_class = None
    serializer_class = serializers.PaymentRefundSerializer

    @extend_schema(
        operation_id="payments_refund",
        summary="Refund a captured payment, fully or partially, to the gateway or the wallet",
        request=serializers.RefundRequestSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={
            201: serializers.PaymentRefundSerializer,
            **problems(400, 401, 403, 404, 409, 502, 503),
        },
    )
    def handle_idempotent(self, request):
        payment_id = self.kwargs["payment_id"]
        data = serializers.RefundRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        payment = one(request.actor, payment_id)
        row = services.refund(
            request.actor,
            payment.pk,
            Money.of(v["amount"], payment.currency) if v["amount"] is not None else None,
            v["method"],
            v["reason"],
            request.headers["Idempotency-Key"].strip(),
        )
        return Response(
            serializers.PaymentRefundSerializer(row).data, status=status.HTTP_201_CREATED
        )


class WebhookView(GenericAPIView):
    """Gateway server-to-server callback (Stripe webhook, SSLCommerz IPN). Replays are no-ops."""

    permission_classes = [AllowAny]
    authentication_classes: list = []
    pagination_class = None
    serializer_class = serializers.PaymentWebhookAckSerializer

    @extend_schema(
        operation_id="payments_webhook",
        summary="Receive a gateway webhook/IPN (signature verified, idempotent)",
        request={"application/json": {"type": "object"}},
        responses={200: serializers.PaymentWebhookAckSerializer, **problems(400, 401, 404, 503)},
    )
    def post(self, request, gateway):
        return Response({"status": webhooks.handle(gateway, request.headers, request.body)})


class ReturnView(GenericAPIView):
    """Browser return from the gateway. SSLCommerz posts here (verified like an IPN); Stripe sends
    the browser here after paying and the webhook is what confirms. Redirects to the storefront."""

    permission_classes = [AllowAny]
    authentication_classes: list = []
    pagination_class = None
    serializer_class = serializers.PaymentWebhookAckSerializer

    @extend_schema(
        operation_id="payments_return",
        summary="Gateway browser return (verifies, then redirects to the storefront)",
        parameters=[
            OpenApiParameter("outcome", str, OpenApiParameter.QUERY),
            OpenApiParameter("purpose", str, OpenApiParameter.QUERY),
        ],
        responses={200: serializers.PaymentWebhookAckSerializer, 302: None, **problems(404, 503)},
    )
    def get(self, request, gateway):
        return self._respond(request, gateway)

    def post(self, request, gateway):
        return self._respond(request, gateway)

    def _respond(self, request, gateway):
        outcome = request.query_params.get("outcome", "")
        result = webhooks.handle_return(gateway, outcome, request.body)
        from django.conf import settings

        topup = request.query_params.get("purpose") == "wallet_topup"
        target = settings.PAYMENTS_TOPUP_RETURN_URL if topup else settings.PAYMENTS_RETURN_URL
        if target:
            return HttpResponseRedirect(f"{target}?{urlencode({'status': result})}")
        return Response({"status": result})
