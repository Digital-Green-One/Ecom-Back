"""Ordering API. Customers read and cancel their own orders only; staff are scoped by role and
store; checkout and every other state change are idempotent or version-checked.
"""

import hashlib

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import SAFE_METHODS, AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.cart.contracts import CartOwner
from apps.identity import contracts as identity
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError
from apps.ordering import checkout, lifecycle, reviews, selectors
from apps.ordering.api import serializers

READERS = RolePermission.for_roles(*selectors.READ_ROLES)
PROBLEM = {"$ref": "#/components/schemas/Problem"}
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER, IDEMPOTENCY_KEY_REQUIRED, PAYMENT_METHOD_UNSUPPORTED",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN, REVIEW_NOT_VERIFIED_PURCHASE",
    404: "ORDER_NOT_FOUND, PRODUCT_NOT_FOUND, ADDRESS_NOT_FOUND",
    409: "EMPTY_CART, ITEM_UNAVAILABLE, STOCK_UNAVAILABLE (with `shortages`), "
    "INVALID_ORDER_TRANSITION, RESERVATION_EXPIRED, IDEMPOTENCY_KEY_REUSED, REVIEW_ALREADY_EXISTS",
    412: "VERSION_CONFLICT",
    422: "COUPON_* (COUPON_NOT_FOUND, COUPON_EXPIRED, COUPON_EXHAUSTED, ...)",
    428: "IF_MATCH_REQUIRED",
}
IF_MATCH = OpenApiParameter(
    "If-Match", OpenApiTypes.STR, OpenApiParameter.HEADER, required=True,
    description='The order `version` being changed, e.g. `"3"`. 428 if absent, 412 if stale.',
)  # fmt: skip
ETAG = OpenApiParameter(
    "ETag", OpenApiTypes.STR, OpenApiParameter.HEADER, response=True, description="Quoted version."
)
IDEMPOTENCY_KEY = OpenApiParameter(
    "Idempotency-Key", OpenApiTypes.STR, OpenApiParameter.HEADER, required=True,
    description="Printable ASCII, at most 255 characters. A replay returns the first response.",
)  # fmt: skip
CART_TOKEN = OpenApiParameter(
    "X-Cart-Token", OpenApiTypes.STR, OpenApiParameter.HEADER, required=False,
    description="Guest cart token; required for guest checkout, ignored for signed-in users.",
)  # fmt: skip


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


def order_response(order, http_status=status.HTTP_200_OK) -> Response:
    data = serializers.OrderSerializer(order).data
    return Response(data, status=http_status, headers={"ETag": etag(order.version)})


class CheckoutView(IdempotentMixin, GenericAPIView):
    """Place a COD order from the cart. Signed-in users and guests (with `X-Cart-Token`)."""

    permission_classes = [AllowAny]
    allow_anonymous = True
    pagination_class = None
    serializer_class = serializers.OrderSerializer

    def _owner(self, request) -> CartOwner:
        user = request.user
        if user and user.is_authenticated:
            return CartOwner(user_id=user.pk)
        return CartOwner(guest_token=request.headers.get("X-Cart-Token"))

    def idempotency_owner(self, request):
        owner = self._owner(request)
        if owner.user_id is not None:
            return owner.user_id
        if owner.guest_token:  # a guest's keys are private to their cart, never the shared `anon:`
            return "guest-" + hashlib.sha256(owner.guest_token.encode()).hexdigest()[:32]
        return None

    @extend_schema(
        operation_id="checkout_create",
        summary="Place a cash-on-delivery order from the cart (idempotent)",
        request=serializers.CheckoutSerializer,
        parameters=[IDEMPOTENCY_KEY, CART_TOKEN],
        responses={201: serializers.OrderSerializer, **problems(400, 404, 409, 422)},
    )
    def handle_idempotent(self, request):
        data = serializers.CheckoutSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = dict(data.validated_data)
        owner = self._owner(request)
        if owner.user_id is None and not owner.guest_token:
            raise ApiError("EMPTY_CART", 409, "The cart is empty.")
        address_id = values.pop("address_id", None)
        if address_id is not None:  # snapshot the saved address; explicitly sent fields win
            saved = identity.get_address(owner.user_id, address_id) if owner.user_id else None
            if saved is None:
                raise ApiError("ADDRESS_NOT_FOUND", 404, "Address not found.")
            for field, value in {
                "customer_name": saved.recipient_name,
                "phone": saved.phone,
                "ship_line1": saved.line1,
                "ship_line2": saved.line2,
                "ship_city": saved.city,
                "ship_district": saved.district,
                "ship_postal_code": saved.postal_code,
            }.items():
                if field not in request.data:  # the serializer defaults hide absence
                    values[field] = value
        order = checkout.place_order(
            owner,
            checkout.CheckoutRequest(
                contact=values,
                coupon_code=values.get("coupon_code") or None,
                payment_method=values["payment_method"],
                use_wallet=values.get("use_wallet"),
                delivery_method=values["delivery_method"],
                pickup_point_id=values.get("pickup_point"),
            ),
        )
        headers = {"Location": f"/api/v1/orders/{order.pk}"} if owner.user_id else {}
        return Response(
            serializers.OrderSerializer(order).data, status=status.HTTP_201_CREATED, headers=headers
        )


class OrdersView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = DefaultCursorPagination
    serializer_class = serializers.OrderSerializer


class OrderListView(OrdersView):
    @extend_schema(
        operation_id="orders_list",
        summary="List orders (customers: their own; warehouse: own stores; staff: all)",
        parameters=[serializers.OrderQuerySerializer],
        responses={200: serializers.OrderSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = parse_query(request, serializers.OrderQuerySerializer)
        queryset = selectors.list_orders(
            request.actor, status=params.get("status"), search=params.get("search", "")
        )
        rows = self.paginate_queryset(queryset)
        return self.get_paginated_response(serializers.OrderSerializer(rows, many=True).data)


class OrderDetailView(OrdersView):
    pagination_class = None

    @extend_schema(
        operation_id="orders_retrieve",
        summary="Get an order (404 when it is not yours / not in your scope)",
        parameters=[ETAG],
        responses={200: serializers.OrderSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return order_response(selectors.get_order(request.actor, pk))


class OrderCancelView(OrdersView):
    pagination_class = None

    @extend_schema(
        operation_id="orders_cancel",
        summary="Cancel an order (customers: pending only; staff: until shipped)",
        request=serializers.CancelSerializer,
        responses={200: serializers.OrderSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        data = serializers.CancelSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        actor = request.actor
        order = selectors.get_order(actor, pk)
        only_from = None
        if actor.is_staff:
            if not actor.has_role(*lifecycle.ROLES_FOR["cancelled"]):
                raise ApiError("FORBIDDEN", 403, "You may not cancel orders.")
        else:
            only_from = ("pending",)
        order = lifecycle.transition(
            order.pk, "cancelled", actor, reason=data.validated_data["reason"], only_from=only_from
        )
        return order_response(selectors.get_order(actor, order.pk))


class OrderTransitionView(OrdersView):
    pagination_class = None

    @extend_schema(
        operation_id="orders_transition",
        summary="Move an order along its lifecycle (staff; If-Match required)",
        request=serializers.TransitionSerializer,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializers.OrderSerializer, **problems(400, 401, 403, 404, 409, 412, 428)},
    )
    def post(self, request, pk):
        actor = request.actor
        if not actor.is_staff:
            raise ApiError("FORBIDDEN", 403, "Staff only.")
        version = require_if_match(request)
        data = serializers.TransitionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        target = data.validated_data["to"]
        order = selectors.get_order(actor, pk)
        if not actor.has_role(*lifecycle.ROLES_FOR[target]):
            raise ApiError("FORBIDDEN", 403, f"Your role may not mark orders {target}.")
        lifecycle.transition(
            order.pk, target, actor, expected_version=version, reason=data.validated_data["reason"]
        )
        return order_response(selectors.get_order(actor, order.pk))


class TrackView(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "order_track"
    pagination_class = None
    serializer_class = serializers.TrackedOrderSerializer

    @extend_schema(
        operation_id="orders_track",
        summary="Guest order tracking by order number and phone",
        parameters=[serializers.TrackQuerySerializer],
        responses={200: serializers.TrackedOrderSerializer, **problems(400, 404)},
    )
    def get(self, request):
        params = parse_query(request, serializers.TrackQuerySerializer)
        order = selectors.track_order(params["number"], params["phone"])
        return Response(serializers.TrackedOrderSerializer(order).data)


class ReviewListView(GenericAPIView):
    pagination_class = DefaultCursorPagination
    serializer_class = serializers.ReviewSerializer

    def get_permissions(self):
        return [AllowAny()] if self.request.method in SAFE_METHODS else [IsAuthenticated()]

    @extend_schema(
        operation_id="product_reviews_list",
        summary="Reviews of a product (all are verified purchases)",
        responses={200: serializers.ReviewSerializer(many=True)},
    )
    def get(self, request, product):
        rows = self.paginate_queryset(selectors.list_reviews(product))
        return self.get_paginated_response(serializers.ReviewSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="product_reviews_create",
        summary="Review a product you received (verified purchase only)",
        request=serializers.ReviewWriteSerializer,
        responses={201: serializers.ReviewSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, product):
        data = serializers.ReviewWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        review = reviews.create_review(request.user.pk, product, **data.validated_data)
        return Response(serializers.ReviewSerializer(review).data, status=status.HTTP_201_CREATED)
