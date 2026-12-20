"""Catalog API views. Reads go through `selectors`, writes through `masters`/`services`/
`pricing`/`publishing`; nothing here touches a model manager."""

import uuid

from django.db.models import Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import SAFE_METHODS, AllowAny
from rest_framework.response import Response

from apps.catalog import masters, pricing, publishing, selectors, services
from apps.catalog.api import filters, serializers
from apps.catalog.api.pagination import CatalogCursorPagination
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.permissions import RolePermission
from apps.kernel.money import Money

WRITERS = RolePermission.for_roles("manager", "admin")
BARCODE_READERS = RolePermission.for_roles("manager", "admin", "warehouse", "cashier")
STAFF_READERS = RolePermission.for_roles(*filters.STAFF_READ_ROLES)

PROBLEM = {"$ref": "#/components/schemas/Problem"}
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
    description="Printable ASCII, at most 128 characters. A replay returns the first response.",
)
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER or IDEMPOTENCY_KEY_REQUIRED",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND (or PRODUCT_NOT_FOUND, VARIANT_NOT_FOUND, MEDIA_NOT_FOUND, BARCODE_NOT_FOUND)",
    409: "A conflict: PRODUCT_NOT_PUBLISHABLE, PRICE_CONFLICT, SKU_CONFLICT, BARCODE_CONFLICT, ...",
    412: "VERSION_CONFLICT",
    428: "IF_MATCH_REQUIRED",
}


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}


def versioned(data, version: int, http_status: int = status.HTTP_200_OK) -> Response:
    return Response(data, status=http_status, headers={"ETag": etag(version)})


class CatalogView(GenericAPIView):
    """Public reads, manager/admin writes; subclasses override `write_permission`."""

    pagination_class = CatalogCursorPagination
    write_permission = WRITERS

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [AllowAny()]
        return [self.write_permission()]


class StaffWriteView(GenericAPIView):
    permission_classes = [WRITERS]
    pagination_class = None


# --- masters ----------------------------------------------------------------------------------


def build_master_views(spec: selectors.MasterSpec):
    serializer_class, query_class = serializers.MASTER_SERIALIZERS[spec.key]
    name = spec.model.__name__

    def staff_flags(request, params) -> tuple[bool, bool]:
        staff = filters.require_staff_params(request, ("include_inactive", "is_active"))
        wants_inactive = params.get("include_inactive", False) or "is_active" in params
        return staff, staff and wants_inactive

    class ListCreate(CatalogView):
        pass

    class Detail(CatalogView):
        pagination_class = None

    class Deactivate(StaffWriteView):
        pass

    ListCreate.__name__ = f"{name}ListCreateView"
    Detail.__name__ = f"{name}DetailView"
    Deactivate.__name__ = f"{name}DeactivateView"
    for view in (ListCreate, Detail, Deactivate):
        view.serializer_class = serializer_class
        view.__qualname__ = view.__name__

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_list",
        summary=f"List {spec.key}",
        description="Public callers see active rows only; staff may pass `include_inactive`.",
        parameters=[query_class],
        responses={200: serializer_class(many=True), **problems(400, 401, 403)},
    )
    def list_(self, request):
        params = filters.parse_query(request, query_class)
        _, include_inactive = staff_flags(request, params)
        parent = params.get("parent")
        self.resolved_ordering = (params.get("ordering", spec.orderings[0]),)
        queryset = selectors.list_masters(
            spec,
            include_inactive=include_inactive,
            is_active=params.get("is_active"),
            search=params.get("search", ""),
            parent_id=parent if isinstance(parent, uuid.UUID) else None,
            roots_only=parent == "null",
            with_products_in_category=params.get("category"),
        )
        page = self.paginate_queryset(queryset)
        return self.get_paginated_response(serializer_class(page, many=True).data)

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_create",
        summary=f"Create a {spec.entity_type}",
        request=serializer_class,
        responses={201: serializer_class, **problems(400, 401, 403)},
        parameters=[ETAG],
    )
    def create(self, request):
        serializer = serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        obj = masters.create_master(
            spec.model, dict(serializer.validated_data), entity_type=spec.entity_type
        )
        return versioned(serializer_class(obj).data, obj.version, status.HTTP_201_CREATED)

    ListCreate.get = list_
    ListCreate.post = create

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_retrieve",
        summary=f"Get a {spec.entity_type}",
        responses={200: serializer_class, **problems(404)},
        parameters=[ETAG],
    )
    def retrieve(self, request, pk):
        staff = filters.is_staff_reader(request)
        obj = selectors.get_master(spec, pk, include_inactive=staff)
        return versioned(serializer_class(obj).data, obj.version)

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_update",
        summary=f"Edit a {spec.entity_type} (partial)",
        request=serializer_class,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializer_class, **problems(400, 401, 403, 404, 412, 428)},
    )
    def partial_update(self, request, pk):
        version = require_if_match(request)
        serializer = serializer_class(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        obj = selectors.get_master(spec, pk, include_inactive=True)
        obj = masters.update_master(
            obj, version, dict(serializer.validated_data), entity_type=spec.entity_type
        )
        return versioned(serializer_class(obj).data, obj.version)

    Detail.get = retrieve
    Detail.patch = partial_update

    @extend_schema(
        operation_id=f"{spec.key.replace('-', '_')}_deactivate",
        summary=f"Deactivate a {spec.entity_type} (masters are never deleted)",
        request=None,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializer_class, **problems(401, 403, 404, 412, 428)},
    )
    def deactivate(self, request, pk):
        version = require_if_match(request)
        obj = selectors.get_master(spec, pk, include_inactive=True)
        obj = masters.deactivate_master(obj, version, entity_type=spec.entity_type)
        return versioned(serializer_class(obj).data, obj.version)

    Deactivate.post = deactivate
    return ListCreate, Detail, Deactivate


# --- products ---------------------------------------------------------------------------------

PRODUCT_ORDER_FIELDS = {"name": "name", "created_at": "created_at", "price": "price_sort"}


def _product_ordering(value: str | None) -> tuple[str, ...]:
    if not value:
        return ("name",)
    descending = value.startswith("-")
    field = PRODUCT_ORDER_FIELDS[value.lstrip("-")]
    return (f"-{field}" if descending else field,)


def product_response(product_id, http_status: int = status.HTTP_200_OK) -> Response:
    product = selectors.get_product(product_id, staff=True)
    return versioned(serializers.ProductSerializer(product).data, product.version, http_status)


class ProductListCreateView(CatalogView):
    serializer_class = serializers.ProductSerializer

    @extend_schema(
        operation_id="products_list",
        summary="List products",
        description=(
            "Public callers see `active` products only. Staff may pass `status` and "
            "`include_archived`. `price` is the lowest current default-list price among active "
            "variants; `in_stock=true` keeps products with an available unit (optionally in "
            "`store`); staff rows carry `available`, the total available units."
        ),
        parameters=[serializers.ProductQuerySerializer],
        responses={200: serializers.ProductListSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = filters.parse_query(request, serializers.ProductQuerySerializer)
        staff = filters.require_staff_params(request, ("status", "include_archived"))
        stores = params.get("store") or None
        self.resolved_ordering = _product_ordering(params.get("ordering"))
        queryset = selectors.list_products(
            staff=staff,
            statuses=params.get("status", ()),
            include_archived=params.get("include_archived", False),
            category_ids=params.get("category", ()),
            brand_ids=params.get("brand", ()),
            style_ids=params.get("style", ()),
            colors=params.get("color", ()),
            sizes=params.get("size", ()),
            min_price=params.get("min_price"),
            max_price=params.get("max_price"),
            variant_ids=(filters.in_stock_variant_ids(stores) if params.get("in_stock") else None),
            search=params.get("search", ""),
        )
        page = self.paginate_queryset(queryset)
        if staff and page:
            totals = filters.available_by_product([p.pk for p in page], stores)
            for product in page:
                product.available_units = totals.get(product.pk, 0)
        return self.get_paginated_response(serializers.ProductListSerializer(page, many=True).data)

    @extend_schema(
        operation_id="products_create",
        summary="Create a draft product (optionally with variants) atomically",
        request=serializers.ProductCreateSerializer,
        parameters=[ETAG],
        responses={201: serializers.ProductSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        serializer = serializers.ProductCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        variants = [dict(v) for v in data.pop("variants", [])]
        product = services.create_product(data, variants)
        return product_response(product.pk, status.HTTP_201_CREATED)


class ProductFacetsView(CatalogView):
    pagination_class = None
    serializer_class = serializers.ProductFacetsSerializer

    @extend_schema(
        operation_id="products_facets",
        summary="Storefront filter facets",
        description=(
            "Public. Over `active` products matching the optional filters: colors and sizes "
            "(active variants) and brands with product counts, the lowest/highest current price "
            "and the number of products in stock. Brand counts ignore `brand`. A root category "
            "includes its children. Cacheable for a minute."
        ),
        parameters=[serializers.ProductFacetsQuerySerializer],
        responses={200: serializers.ProductFacetsSerializer, **problems(400)},
    )
    def get(self, request):
        params = filters.parse_query(request, serializers.ProductFacetsQuerySerializer)
        data = selectors.product_facets(
            category_ids=params.get("category", ()),
            brand_ids=params.get("brand", ()),
            search=params.get("search", ""),
            in_stock_variant_ids=filters.in_stock_variant_ids(None),
        )
        for key in ("price_min", "price_max"):
            data[key] = (
                serializers.money_dict(data[key])["amount"] if data[key] is not None else None
            )
        response = Response(serializers.ProductFacetsSerializer(data).data)
        response["Cache-Control"] = "public, max-age=60"
        return response


class ProductDetailView(CatalogView):
    pagination_class = None
    serializer_class = serializers.ProductSerializer

    @extend_schema(
        operation_id="products_retrieve",
        summary="Get a product by id or slug",
        responses={200: serializers.ProductSerializer, **problems(404)},
        parameters=[ETAG, OpenApiParameter("ref", OpenApiTypes.STR, OpenApiParameter.PATH)],
    )
    def get(self, request, ref):
        product = selectors.get_product(ref, staff=filters.is_staff_reader(request))
        return versioned(serializers.ProductSerializer(product).data, product.version)

    @extend_schema(
        operation_id="products_update",
        summary="Edit a product (partial; code, slug and status are not editable here)",
        request=serializers.ProductUpdateSerializer,
        parameters=[
            IF_MATCH,
            ETAG,
            OpenApiParameter("ref", OpenApiTypes.STR, OpenApiParameter.PATH),
        ],
        responses={200: serializers.ProductSerializer, **problems(400, 401, 403, 404, 412, 428)},
    )
    def patch(self, request, ref):
        version = require_if_match(request)
        serializer = serializers.ProductUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        product = selectors.get_product(ref, staff=True)
        services.update_product(product.pk, version, dict(serializer.validated_data))
        return product_response(product.pk)


class ProductCommandView(StaffWriteView):
    serializer_class = serializers.ProductSerializer
    command = staticmethod(publishing.publish_product)

    def post(self, request, pk):
        version = require_if_match(request)
        selectors.get_product(pk, staff=True)  # 404 before 412
        self.command(pk, version)
        return product_response(pk)


class ProductPublishView(ProductCommandView):
    command = staticmethod(publishing.publish_product)

    @extend_schema(
        operation_id="products_publish",
        summary="Publish a product (needs an active, priced variant)",
        request=None,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializers.ProductSerializer, **problems(401, 403, 404, 409, 412, 428)},
    )
    def post(self, request, pk):
        return super().post(request, pk)


class ProductArchiveView(ProductCommandView):
    command = staticmethod(publishing.archive_product)

    @extend_schema(
        operation_id="products_archive",
        summary="Archive a product and deactivate its variants",
        request=None,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializers.ProductSerializer, **problems(401, 403, 404, 409, 412, 428)},
    )
    def post(self, request, pk):
        return super().post(request, pk)


# --- variants ---------------------------------------------------------------------------------


def variant_response(variant_id, http_status: int = status.HTTP_200_OK) -> Response:
    variant = selectors.get_variant(variant_id)
    prices = selectors.prices_for([variant])
    data = serializers.VariantSerializer(variant, context={"prices": prices}).data
    return versioned(data, variant.version, http_status)


class ProductVariantCreateView(StaffWriteView):
    serializer_class = serializers.VariantSerializer

    @extend_schema(
        operation_id="products_variants_create",
        summary="Add a variant (SKU and barcode are generated unless given)",
        request=serializers.VariantInputSerializer,
        parameters=[ETAG],
        responses={201: serializers.VariantSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        serializer = serializers.VariantInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        variant = services.add_variant(pk, dict(serializer.validated_data))
        return variant_response(variant.pk, status.HTTP_201_CREATED)


class VariantDetailView(StaffWriteView):
    serializer_class = serializers.VariantSerializer

    @extend_schema(
        operation_id="variants_update",
        summary="Edit a variant (SKU and barcode are read-only)",
        request=serializers.VariantUpdateSerializer,
        parameters=[IF_MATCH, ETAG],
        responses={200: serializers.VariantSerializer, **problems(400, 401, 403, 404, 412, 428)},
    )
    def patch(self, request, pk):
        version = require_if_match(request)
        serializer = serializers.VariantUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        services.update_variant(pk, version, dict(serializer.validated_data))
        return variant_response(pk)


class VariantPriceView(IdempotentMixin, CatalogView):
    """`GET` the price history (staff readers); `POST` appends a price (manager/admin)."""

    serializer_class = serializers.PriceSerializer
    allow_anonymous = False

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [STAFF_READERS()]
        return [WRITERS()]

    @extend_schema(
        operation_id="variants_prices_list",
        summary="Price history of a variant, newest first",
        responses={200: serializers.PriceSerializer(many=True), **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        self.resolved_ordering = ("-effective_from",)
        page = self.paginate_queryset(selectors.price_history(pk))
        return self.get_paginated_response(serializers.PriceSerializer(page, many=True).data)

    @extend_schema(
        operation_id="variants_prices_create",
        summary="Append a price (history is never edited)",
        request=serializers.PriceInputSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.PriceSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def handle_idempotent(self, request):
        serializer = serializers.PriceInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        price = pricing.set_price(
            self.kwargs["pk"],
            Money.of(data["amount"]),
            data.get("effective_from"),
        )
        return Response(serializers.PriceSerializer(price).data, status=status.HTTP_201_CREATED)


# --- media ------------------------------------------------------------------------------------


class ProductMediaCreateView(StaffWriteView):
    serializer_class = serializers.MediaSerializer

    @extend_schema(
        operation_id="products_media_create",
        summary="Attach media; a new primary demotes the old one",
        request=serializers.MediaInputSerializer,
        responses={201: serializers.MediaSerializer, **problems(400, 401, 403, 404)},
    )
    def post(self, request, pk):
        serializer = serializers.MediaInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        media = services.add_media(pk, **data)
        return Response(serializers.MediaSerializer(media).data, status=status.HTTP_201_CREATED)


class MediaSetPrimaryView(StaffWriteView):
    serializer_class = serializers.MediaSerializer

    @extend_schema(
        operation_id="media_set_primary",
        summary="Make this media the product's primary image",
        request=None,
        responses={200: serializers.MediaSerializer, **problems(400, 401, 403, 404)},
    )
    def post(self, request, pk):
        media = services.set_primary_media(pk)
        return Response(serializers.MediaSerializer(media).data)


class MediaRemoveView(StaffWriteView):
    serializer_class = serializers.MediaSerializer

    @extend_schema(
        operation_id="media_remove",
        summary="Remove media (hard delete; media is the only deletable catalog data)",
        request=None,
        responses={204: OpenApiResponse(description="Removed."), **problems(401, 403, 404)},
    )
    def post(self, request, pk):
        services.remove_media(pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- barcode lookup ---------------------------------------------------------------------------


class VariantSearchView(GenericAPIView):
    """Find variants by product name, SKU or barcode: a handy alternative to scanning."""

    permission_classes = [BARCODE_READERS]
    serializer_class = serializers.VariantSearchHitSerializer
    pagination_class = None

    @extend_schema(
        operation_id="variants_search",
        summary="Search variants by product name, SKU or barcode (staff only, max 10)",
        parameters=[OpenApiParameter("q", OpenApiTypes.STR, required=True)],
        responses={200: serializers.VariantSearchHitSerializer(many=True), **problems(401, 403)},
    )
    def get(self, request):
        term = request.query_params.get("q", "").strip()
        if len(term) < 2:
            return Response([])
        rows = (
            selectors.ProductVariant.objects.filter(is_active=True)
            .filter(
                Q(sku__icontains=term)
                | Q(barcode__icontains=term)
                | Q(product__name__icontains=term)
            )
            .exclude(product__status="archived")
            .select_related("product")
            .order_by("product__name", "sku")[:10]
        )
        data = [
            {
                "variant_id": v.pk,
                "product_id": v.product_id,
                "product_name": v.product.name,
                "sku": v.sku,
                "barcode": v.barcode,
                "color": v.color,
                "size": v.size,
            }
            for v in rows
        ]
        return Response(serializers.VariantSearchHitSerializer(data, many=True).data)


class BarcodeLookupView(GenericAPIView):
    permission_classes = [BARCODE_READERS]
    serializer_class = serializers.BarcodeVariantSerializer
    pagination_class = None

    @extend_schema(
        operation_id="barcodes_retrieve",
        summary="Resolve a barcode to its variant (staff only)",
        responses={200: serializers.BarcodeVariantSerializer, **problems(401, 403, 404)},
    )
    def get(self, request, code):
        variant = selectors.variant_by_barcode(code)
        if variant is None:
            raise selectors.BarcodeNotFound(f"no variant has barcode {code!r}")
        price = selectors.prices_for([variant]).get(variant.pk)
        data = {
            "variant_id": variant.pk,
            "product_id": variant.product_id,
            "product_name": variant.product.name,
            "product_status": variant.product.status,
            "sku": variant.sku,
            "barcode": variant.barcode,
            "color": variant.color,
            "size": variant.size,
            "attributes": variant.attributes,
            "is_active": variant.is_active,
            "tax_percent": str(variant.product.tax_rate.percent),
            "price": serializers.money_dict(price.amount, price.currency) if price else None,
        }
        return Response(serializers.BarcodeVariantSerializer(data).data)
