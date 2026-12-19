"""Cart API: signed-in users or guests (`X-Cart-Token`, minted by the first add). Prices and
stock are always computed server-side; a guest cart is folded into the user's on sign-in.
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.cart import services, wishlist
from apps.cart.api import serializers
from apps.cart.services import CartOwner
from apps.kernel.api.query import parse_query
from apps.kernel.money import Money
from apps.promotions import contracts as promotions

PROBLEM = {"$ref": "#/components/schemas/Problem"}
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER, QTY_TOO_LARGE, CUSTOM_FIT_NOT_ALLOWED",
    401: "UNAUTHENTICATED, CUSTOM_FIT_LOGIN_REQUIRED",
    404: "VARIANT_NOT_FOUND, CART_LINE_NOT_FOUND, PRODUCT_NOT_FOUND, WISHLIST_ITEM_NOT_FOUND, "
    "MEASUREMENT_PROFILE_NOT_FOUND",
    409: "STOCK_UNAVAILABLE (with `shortages`), WISHLIST_FULL",
    422: "COUPON_NOT_FOUND, COUPON_EXPIRED, COUPON_EXHAUSTED, COUPON_MIN_SUBTOTAL, ...",
}
CART_TOKEN = OpenApiParameter(
    "X-Cart-Token",
    OpenApiTypes.STR,
    OpenApiParameter.HEADER,
    required=False,
    description="Guest cart token (from `cart_token`); ignored for signed-in users beyond a merge.",
)


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


def owner_of(request) -> CartOwner:
    user = request.user
    user_id = user.pk if user and user.is_authenticated else None
    token = request.headers.get("X-Cart-Token")
    if user_id is not None and token:
        services.merge_guest_into_user(user_id, token)
        token = None
    return CartOwner(user_id, token)


def render(owner: CartOwner, coupon: str | None = None, cart_token: str | None = None):
    snap = services.snapshot(owner)
    priced = [
        promotions.PricingLine(ln.variant_id, ln.product_id, ln.unit_price, ln.qty)
        for ln in snap.lines
        if ln.unit_price is not None and "UNAVAILABLE" not in ln.issues
    ]
    if priced:
        quote = promotions.apply(priced, coupon, owner.user_id)
        subtotal, discount, total = quote.subtotal, quote.discount_total, quote.total
        applied, free_delivery = quote.applied, quote.free_delivery
    else:
        subtotal = discount = total = Money.of("0")
        applied, free_delivery = (), False
    data = {
        "id": snap.cart_id,
        "cart_token": cart_token,
        "lines": [
            {
                **{k: getattr(ln, k) for k in ("variant_id", "product_id", "product_name", "sku")},
                **{k: getattr(ln, k) for k in ("color", "size", "qty", "available", "issues")},
                **{
                    k: getattr(ln, k)
                    for k in (
                        "allows_custom_fit",
                        "custom_fit",
                        "measurement_profile_id",
                        "measurement_name",
                    )
                },
                "unit_price": ln.unit_price.amount if ln.unit_price else None,
                "line_total": ln.line_total.amount if ln.line_total else None,
            }
            for ln in snap.lines
        ],
        "subtotal": subtotal.amount,
        "discount_total": discount.amount,
        "total": total.amount,
        "applied": [
            {
                "promotion_id": a.promotion_id,
                "name": a.name,
                "code": a.code,
                "kind": a.kind,
                "amount": a.amount.amount,
            }
            for a in applied
        ],
        "free_delivery": free_delivery,
        "weight_kg": snap.weight_kg,
        "checkoutable": snap.is_checkoutable,
    }
    return serializers.CartSerializer(data).data  # Decimal -> "100.00", never a float


class CartBase(GenericAPIView):
    permission_classes = [AllowAny]
    pagination_class = None
    serializer_class = serializers.CartSerializer


class CartView(CartBase):
    @extend_schema(
        operation_id="cart_retrieve",
        summary="The current cart, priced; `?coupon=` previews a coupon",
        parameters=[serializers.CartQuerySerializer, CART_TOKEN],
        responses={200: serializers.CartSerializer, **problems(400, 422)},
    )
    def get(self, request):
        params = parse_query(request, serializers.CartQuerySerializer)
        return Response(render(owner_of(request), params.get("coupon")))

    @extend_schema(
        operation_id="cart_clear",
        summary="Empty the cart",
        parameters=[CART_TOKEN],
        responses={200: serializers.CartSerializer},
    )
    def delete(self, request):
        owner = owner_of(request)
        services.clear(owner)
        return Response(render(owner))


class CartLinesView(CartBase):
    @extend_schema(
        operation_id="cart_lines_add",
        summary="Add units of a variant (creates a guest cart and token when needed)",
        request=serializers.AddLineSerializer,
        parameters=[CART_TOKEN],
        responses={201: serializers.CartSerializer, **problems(400, 401, 404, 409)},
    )
    def post(self, request):
        data = serializers.AddLineSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        owner = owner_of(request)
        cart, token = services.add_line(
            owner, data.validated_data["variant"], data.validated_data["qty"], data.fit()
        )
        if token:
            owner = CartOwner(None, token)
        return Response(render(owner, cart_token=token), status=status.HTTP_201_CREATED)


class CartLineView(CartBase):
    @extend_schema(
        operation_id="cart_lines_update",
        summary="Set a line's quantity (0 removes it); can attach or clear a measurement profile",
        request=serializers.SetQtySerializer,
        parameters=[CART_TOKEN],
        responses={200: serializers.CartSerializer, **problems(400, 401, 404, 409)},
    )
    def patch(self, request, variant):
        data = serializers.SetQtySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        owner = owner_of(request)
        services.set_qty(owner, variant, data.validated_data["qty"], data.fit())
        return Response(render(owner))

    @extend_schema(
        operation_id="cart_lines_remove",
        summary="Remove a line",
        parameters=[CART_TOKEN],
        responses={200: serializers.CartSerializer, **problems(404)},
    )
    def delete(self, request, variant):
        owner = owner_of(request)
        services.set_qty(owner, variant, 0)
        return Response(render(owner))


class WishlistView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    pagination_class = None
    serializer_class = serializers.WishlistSerializer

    @extend_schema(
        operation_id="wishlist_list",
        summary="The signed-in customer's saved products (newest first, at most 200)",
        responses={200: serializers.WishlistSerializer, **problems(401)},
    )
    def get(self, request):
        rows = wishlist.list_entries(request.user.pk)
        return Response(serializers.WishlistSerializer({"results": rows}).data)


class WishlistItemView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    pagination_class = None
    serializer_class = serializers.WishlistSerializer

    @extend_schema(
        operation_id="wishlist_add",
        summary="Save a product (idempotent: 201 when new, 200 when already saved)",
        request=None,
        responses={201: None, 200: None, **problems(401, 404, 409)},
    )
    def put(self, request, product):
        created = wishlist.add(request.user.pk, product)
        return Response(status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @extend_schema(
        operation_id="wishlist_remove",
        summary="Remove a product (idempotent)",
        responses={204: None, **problems(401)},
    )
    def delete(self, request, product):
        wishlist.remove(request.user.pk, product)
        return Response(status=status.HTTP_204_NO_CONTENT)


class WishlistMoveView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    pagination_class = None
    serializer_class = serializers.CartSerializer

    @extend_schema(
        operation_id="wishlist_move_to_cart",
        summary="Put a variant of a saved product into the cart and drop it from the wishlist",
        request=serializers.MoveToCartSerializer,
        responses={200: serializers.CartSerializer, **problems(400, 401, 404, 409)},
    )
    def post(self, request, product):
        data = serializers.MoveToCartSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        wishlist.move_to_cart(
            request.user.pk, product, data.validated_data["variant"], data.validated_data["qty"]
        )
        return Response(render(CartOwner(user_id=request.user.pk)))
