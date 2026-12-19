"""Point-of-sale API for cashiers, managers and admins, plus customer search for staff."""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.ordering import pos, selectors
from apps.ordering.api import pos_serializers as serializers
from apps.ordering.api.docs import problems
from apps.ordering.api.serializers import OrderSerializer

IDEMPOTENCY_KEY = OpenApiParameter(
    "Idempotency-Key", OpenApiTypes.STR, OpenApiParameter.HEADER, required=True,
    description="Printable ASCII, at most 255 characters. A replay returns the first response.",
)  # fmt: skip


class PosOrderView(IdempotentMixin, GenericAPIView):
    permission_classes = [RolePermission.for_roles(*pos.POS_ROLES)]
    pagination_class = None
    serializer_class = OrderSerializer

    @extend_schema(
        operation_id="pos_orders_create",
        summary="Sell from a store to a walk-in customer, paid at the counter (idempotent)",
        description=(
            "Prices come from the catalog, stock leaves the given store immediately and the "
            "order is recorded as paid and delivered. Cashiers may only sell from their own "
            "stores. 409 `STOCK_UNAVAILABLE` lists the shortages and nothing is saved."
        ),
        request=serializers.PosOrderSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: OrderSerializer, **problems(400, 401, 403, 404, 409, 422)},
    )
    def handle_idempotent(self, request):
        data = serializers.PosOrderSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        order = pos.place_pos_order(
            request.actor,
            pos.PosRequest(
                store_id=v["store_id"],
                lines=tuple((line["variant"], line["qty"]) for line in v["lines"]),
                customer_name=v["customer_name"],
                phone=v["phone"],
                payment_method=v["payment_method"],
                coupon_code=v["coupon_code"] or None,
                note=v["note"],
            ),
        )
        order = selectors.get_order(request.actor, order.pk)
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)


class CustomerSearchView(GenericAPIView):
    permission_classes = [RolePermission.for_roles("admin", "manager", "cashier", "support")]
    pagination_class = None
    serializer_class = serializers.CustomerSerializer

    @extend_schema(
        operation_id="customers_search",
        summary="Find customers by name or phone from their orders (staff)",
        parameters=[serializers.CustomerQuerySerializer],
        responses={200: serializers.CustomerSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = parse_query(request, serializers.CustomerQuerySerializer)
        rows = selectors.customer_search(
            params.get("search", ""), repeat_only=params["repeat"], limit=params["limit"]
        )
        return Response(serializers.CustomerSerializer(rows, many=True).data)
