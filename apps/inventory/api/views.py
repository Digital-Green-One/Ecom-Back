"""Inventory API views. Reads go through `selectors` (always with the request's `Actor`),
writes through the domain services; nothing here touches a model manager.

Every state-changing `/stock/*` POST requires `Idempotency-Key`; the scope check runs inside
`handle_idempotent`, so an out-of-scope 404 releases the key. Reservations are not exposed.
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from apps.catalog import contracts as catalog
from apps.inventory import counts, receiving, selectors, services, transfers
from apps.inventory.api import filters, serializers
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission

READERS = RolePermission.for_roles(*selectors.READ_ROLES)
STOCK_WRITERS = RolePermission.for_roles(*selectors.WRITE_ROLES)
STORE_WRITERS = RolePermission.for_roles(*selectors.GLOBAL_WRITE_ROLES)

PROBLEM = {"$ref": "#/components/schemas/Problem"}
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER, IDEMPOTENCY_KEY_REQUIRED, REASON_REQUIRED, ...",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "STORE_NOT_FOUND, VARIANT_NOT_FOUND, TRANSFER_NOT_FOUND or COUNT_NOT_FOUND",
    409: "STOCK_UNAVAILABLE (with `shortages`), TRANSFER_NOT_CANCELLABLE, COUNT_NOT_OPEN, ...",
    412: "VERSION_CONFLICT",
    428: "IF_MATCH_REQUIRED",
}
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
    description="Printable ASCII, at most 255 characters. A replay returns the first response.",
)


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


class InventoryCursorPagination(DefaultCursorPagination):
    """Ordering comes from the view's `ordering`; `id` is the tie-breaker."""

    def get_ordering(self, request, queryset, view):
        return (*view.ordering, "id")


class InventoryView(GenericAPIView):
    permission_classes = [READERS]
    pagination_class = InventoryCursorPagination
    ordering = ("-created_at",)

    @property
    def actor(self):
        return self.request.actor

    @property
    def show_cost(self) -> bool:
        return self.actor.has_role(*selectors.COST_ROLES)

    def page(self, queryset, serializer_class):
        rows = self.paginate_queryset(queryset)
        data = serializer_class(rows, many=True, context={"show_cost": self.show_cost}).data
        return self.get_paginated_response(data)


class StockWriteView(IdempotentMixin, InventoryView):
    """GET for readers; idempotent POST for stock writers."""

    allow_anonymous = False

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [READERS()]
        return [STOCK_WRITERS()]

    def body(self, serializer_class) -> dict:
        serializer = serializer_class(data=self.request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data


def lines_of(data) -> list:
    return [(line["variant"], line["qty"]) for line in data["lines"]]


# --- stores -----------------------------------------------------------------------------------


def store_response(store, http_status=status.HTTP_200_OK) -> Response:
    data = serializers.StoreSerializer(store).data
    return Response(data, status=http_status, headers={"ETag": etag(store.version)})


class StoreListView(InventoryView):
    serializer_class = serializers.StoreSerializer
    ordering = ("name",)

    def get_permissions(self):
        return [READERS()] if self.request.method in SAFE_METHODS else [STORE_WRITERS()]

    @extend_schema(
        operation_id="stores_list",
        summary="List stores (warehouse/cashier: own stores only)",
        parameters=[serializers.StoreQuerySerializer],
        responses={200: serializers.StoreSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = filters.parse_query(request, serializers.StoreQuerySerializer)
        queryset = selectors.list_stores(
            self.actor,
            include_inactive=params.get("include_inactive", False),
            kind=params.get("kind"),
            search=params.get("search", ""),
        )
        return self.page(queryset, serializers.StoreSerializer)

    @extend_schema(
        operation_id="stores_create",
        summary="Create a store (manager/admin)",
        request=serializers.StoreSerializer,
        parameters=[ETAG],
        responses={201: serializers.StoreSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        serializer = serializers.StoreSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        store = services.create_store(dict(serializer.validated_data))
        return store_response(store, status.HTTP_201_CREATED)


class StoreDetailView(InventoryView):
    serializer_class = serializers.StoreSerializer
    pagination_class = None

    def get_permissions(self):
        return [READERS()] if self.request.method in SAFE_METHODS else [STORE_WRITERS()]

    @extend_schema(
        operation_id="stores_retrieve",
        summary="Get a store",
        parameters=[ETAG],
        responses={200: serializers.StoreSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return store_response(selectors.get_store(self.actor, pk))

    @extend_schema(
        operation_id="stores_update",
        summary="Edit a store (partial; manager/admin)",
        request=serializers.StoreSerializer,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializers.StoreSerializer, **problems(400, 401, 403, 404, 412, 428)},
    )
    def patch(self, request, pk):
        version = require_if_match(request)
        serializer = serializers.StoreSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        store = selectors.get_store(self.actor, pk)
        store = services.update_store(store, version, dict(serializer.validated_data))
        return store_response(store)


# --- levels and movements ---------------------------------------------------------------------


class LevelListView(InventoryView):
    serializer_class = serializers.LevelSerializer
    ordering = ("created_at",)

    @extend_schema(
        operation_id="stock_levels_list",
        summary="Stock levels (on_hand, reserved, available), scoped to the caller's stores",
        parameters=[serializers.LevelQuerySerializer],
        responses={200: serializers.LevelSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = filters.parse_query(request, serializers.LevelQuerySerializer)
        variant_ids = params.get("variant") or None
        if params.get("product"):
            by_product = catalog.variant_ids_for_products(params["product"])
            from_products = {v for ids in by_product.values() for v in ids}
            variant_ids = from_products & set(variant_ids) if variant_ids else from_products
        queryset = selectors.list_levels(
            self.actor,
            store_ids=params.get("store", ()),
            variant_ids=variant_ids,
            low_stock=params.get("low_stock"),
        )
        rows = self.paginate_queryset(queryset)
        snapshots = catalog.get_variants({row.variant_id for row in rows}) if rows else {}
        data = [serializers.level_dict(row, snapshots) for row in rows]
        return self.get_paginated_response(serializers.LevelSerializer(data, many=True).data)


class MovementListView(InventoryView):
    serializer_class = serializers.MovementSerializer

    @extend_schema(
        operation_id="stock_movements_list",
        summary="The stock ledger, newest first, scoped to the caller's stores",
        parameters=[serializers.MovementQuerySerializer],
        responses={200: serializers.MovementSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = filters.parse_query(request, serializers.MovementQuerySerializer)
        queryset = selectors.list_movements(
            self.actor,
            store_ids=params.get("store", ()),
            variant_ids=params.get("variant", ()),
            types=params.get("type", ()),
            reference_id=params.get("reference_id"),
        )
        return self.page(queryset, serializers.MovementSerializer)


# --- receipts and adjustments -----------------------------------------------------------------


class ReceiptView(StockWriteView):
    serializer_class = serializers.ReceiptSerializer
    pagination_class = None

    @extend_schema(
        operation_id="stock_receipts_create",
        summary="Receive goods into a store (warehouse: own stores; manager/admin)",
        request=serializers.ReceiptInputSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.ReceiptSerializer, **problems(400, 401, 403, 404)},
    )
    def post(self, request):
        return super().post(request)

    @staticmethod
    def line_costs(data) -> dict:
        """variant -> unit cost; a variant on several lines gets the qty-weighted cost, or none
        if any of its lines has no cost."""
        qty, total, missing = {}, {}, set()
        for line in data["lines"]:
            v = line["variant"]
            qty[v] = qty.get(v, 0) + line["qty"]
            if line.get("unit_cost") is None:
                missing.add(v)
            else:
                total[v] = total.get(v, 0) + line["unit_cost"] * line["qty"]
        return {v: total[v] / qty[v] for v in total if v not in missing}

    def handle_idempotent(self, request):
        data = self.body(serializers.ReceiptInputSerializer)
        store = selectors.writable_store(self.actor, data["store"])
        movements = receiving.receive_stock(
            store.pk,
            lines_of(data),
            reference=data.get("reference", ""),
            actor_id=self.actor.user_id,
            unit_costs=self.line_costs(data) if self.show_cost else None,
        )
        for m in movements:
            m.store = store
        body = serializers.ReceiptSerializer(
            {"movements": movements}, context={"show_cost": self.show_cost}
        ).data
        return Response(body, status=status.HTTP_201_CREATED)


class AdjustmentView(StockWriteView):
    serializer_class = serializers.MovementSerializer
    pagination_class = None

    @extend_schema(
        operation_id="stock_adjustments_create",
        summary="Signed manual correction with a reason",
        request=serializers.AdjustmentInputSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.MovementSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request):
        return super().post(request)

    def handle_idempotent(self, request):
        data = self.body(serializers.AdjustmentInputSerializer)
        pk = data["store"]
        if not selectors.can_write(self.actor, pk):
            raise selectors.StoreNotFound()
        store = selectors.active_store(pk, allow_inactive=data["delta"] < 0)
        movement = receiving.adjust_stock(
            store.pk, data["variant"], data["delta"], data["reason"], self.actor.user_id
        )
        movement.store = store
        body = serializers.MovementSerializer(movement).data
        return Response(body, status=status.HTTP_201_CREATED)


# --- transfers --------------------------------------------------------------------------------


def transfer_response(actor, transfer_id, http_status=status.HTTP_200_OK) -> Response:
    transfer = selectors.get_transfer(actor, transfer_id)
    return Response(serializers.TransferSerializer(transfer).data, status=http_status)


class TransferListView(StockWriteView):
    serializer_class = serializers.TransferSerializer

    @extend_schema(
        operation_id="stock_transfers_list",
        summary="Transfers touching the caller's stores",
        parameters=[serializers.TransferQuerySerializer],
        responses={200: serializers.TransferSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = filters.parse_query(request, serializers.TransferQuerySerializer)
        queryset = selectors.list_transfers(
            self.actor, statuses=params.get("status", ()), store_ids=params.get("store", ())
        )
        return self.page(queryset, serializers.TransferSerializer)

    @extend_schema(
        operation_id="stock_transfers_create",
        summary="Create a draft transfer (caller must hold the source or destination store)",
        request=serializers.TransferInputSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.TransferSerializer, **problems(400, 401, 403, 404)},
    )
    def post(self, request):
        return super().post(request)

    def handle_idempotent(self, request):
        data = self.body(serializers.TransferInputSerializer)
        source, destination = data["from_store"], data["to_store"]
        if not (
            selectors.can_write(self.actor, source) or selectors.can_write(self.actor, destination)
        ):
            raise selectors.StoreNotFound()
        transfer = transfers.create_transfer(
            source,
            destination,
            lines_of(data),
            note=data.get("note", ""),
            actor_id=self.actor.user_id,
        )
        return transfer_response(self.actor, transfer.pk, status.HTTP_201_CREATED)


class TransferDetailView(InventoryView):
    serializer_class = serializers.TransferSerializer
    pagination_class = None

    @extend_schema(
        operation_id="stock_transfers_retrieve",
        summary="Get a transfer with its lines and in-transit quantities",
        responses={200: serializers.TransferSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return transfer_response(self.actor, pk)


class TransferActionView(StockWriteView):
    """Base for dispatch/receive/cancel/close: `side` names whose store the caller must hold."""

    serializer_class = serializers.TransferSerializer
    pagination_class = None
    side = "source"  # "source", "destination" or "either"

    def check_scope(self, transfer) -> None:
        source = selectors.can_write(self.actor, transfer.from_store_id)
        destination = selectors.can_write(self.actor, transfer.to_store_id)
        allowed = {"source": source, "destination": destination, "either": source or destination}
        if not allowed[self.side]:
            raise selectors.TransferNotFound()

    def handle_idempotent(self, request):
        transfer = selectors.get_transfer(self.actor, self.kwargs["pk"])
        self.check_scope(transfer)
        self.act(transfer, request)
        return transfer_response(self.actor, transfer.pk)

    def act(self, transfer, request) -> None:
        raise NotImplementedError


class TransferDispatchView(TransferActionView):
    side = "source"

    @extend_schema(
        operation_id="stock_transfers_dispatch",
        summary="Ship a draft transfer (source store; all-or-nothing)",
        request=None,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.TransferSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def act(self, transfer, request):
        transfers.dispatch(transfer.pk, actor_id=self.actor.user_id)


class TransferReceiveView(TransferActionView):
    side = "destination"

    @extend_schema(
        operation_id="stock_transfers_receive",
        summary="Book arrived units in at the destination (partial allowed)",
        request=serializers.TransferReceiveSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.TransferSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def act(self, transfer, request):
        data = self.body(serializers.TransferReceiveSerializer)
        received: dict = {}
        for variant, qty in lines_of(data):
            received[variant] = received.get(variant, 0) + qty
        transfers.receive(transfer.pk, received, actor_id=self.actor.user_id)


class TransferCancelView(TransferActionView):
    side = "source"

    @extend_schema(
        operation_id="stock_transfers_cancel",
        summary="Cancel a draft, or an in-transit transfer before any receipt",
        request=None,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.TransferSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def act(self, transfer, request):
        transfers.cancel(transfer.pk, actor_id=self.actor.user_id)


class TransferCloseView(TransferActionView):
    side = "either"

    @extend_schema(
        operation_id="stock_transfers_close",
        summary="Close an in-transit transfer, writing off what never arrived",
        request=serializers.ReasonSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.TransferSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def act(self, transfer, request):
        data = self.body(serializers.ReasonSerializer)
        transfers.close(transfer.pk, data["reason"], actor_id=self.actor.user_id)


# --- counts -----------------------------------------------------------------------------------


def count_response(actor, count_id, http_status=status.HTTP_200_OK) -> Response:
    count = selectors.get_count(actor, count_id)
    return Response(serializers.CountSerializer(count).data, status=http_status)


class CountListView(StockWriteView):
    serializer_class = serializers.CountSerializer

    @extend_schema(
        operation_id="stock_counts_list",
        summary="Stock counts in the caller's stores",
        parameters=[serializers.CountQuerySerializer],
        responses={200: serializers.CountSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = filters.parse_query(request, serializers.CountQuerySerializer)
        queryset = selectors.list_counts(
            self.actor, statuses=params.get("status", ()), store_ids=params.get("store", ())
        )
        return self.page(queryset, serializers.CountSerializer)

    @extend_schema(
        operation_id="stock_counts_create",
        summary="Open a stock count (snapshots expected levels)",
        request=serializers.CountInputSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.CountSerializer, **problems(400, 401, 403, 404)},
    )
    def post(self, request):
        return super().post(request)

    def handle_idempotent(self, request):
        data = self.body(serializers.CountInputSerializer)
        store = selectors.writable_store(self.actor, data["store"])
        count = counts.start_count(store.pk, data.get("variants"), actor_id=self.actor.user_id)
        return count_response(self.actor, count.pk, status.HTTP_201_CREATED)


class CountDetailView(InventoryView):
    serializer_class = serializers.CountSerializer
    pagination_class = None

    @extend_schema(
        operation_id="stock_counts_retrieve",
        summary="Get a stock count with its lines",
        responses={200: serializers.CountSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return count_response(self.actor, pk)


class CountActionView(StockWriteView):
    serializer_class = serializers.CountSerializer
    pagination_class = None

    def writable_count(self):
        count = selectors.get_count(self.actor, self.kwargs["pk"])
        if not selectors.can_write(self.actor, count.store_id):
            raise selectors.CountNotFound()
        return count


class CountLineView(CountActionView):
    @extend_schema(
        operation_id="stock_counts_lines_record",
        summary="Record the counted quantity of a variant",
        request=serializers.CountLineInputSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.CountSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def handle_idempotent(self, request):
        count = self.writable_count()
        data = self.body(serializers.CountLineInputSerializer)
        counts.record_count(count.pk, data["variant"], data["counted"])
        return count_response(self.actor, count.pk)


class CountFinalizeView(CountActionView):
    serializer_class = serializers.CountFinalizeSerializer

    @extend_schema(
        operation_id="stock_counts_finalize",
        summary="Finalize: one adjustment per differing line (not repeatable)",
        request=None,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.CountFinalizeSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def handle_idempotent(self, request):
        count = self.writable_count()
        movements = counts.finalize_count(count.pk, actor_id=self.actor.user_id)
        for m in movements:
            m.store = count.store
        count = selectors.get_count(self.actor, count.pk)
        body = serializers.CountFinalizeSerializer({"count": count, "movements": movements}).data
        return Response(body)


class CountCancelView(CountActionView):
    @extend_schema(
        operation_id="stock_counts_cancel",
        summary="Cancel an open stock count",
        request=None,
        parameters=[IDEMPOTENCY_KEY],
        responses={200: serializers.CountSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def handle_idempotent(self, request):
        count = self.writable_count()
        counts.cancel_count(count.pk)
        return count_response(self.actor, count.pk)
