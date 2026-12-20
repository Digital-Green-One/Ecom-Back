"""Marketing API. Staff (admin, manager) manage provider settings; the storefront reads the public
config (enabled providers' public ids only, cacheable, no secrets, no PII)."""

from django.conf import settings
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.permissions import RolePermission
from apps.kernel.errors import ApiError
from apps.marketing import contracts, services
from apps.marketing.api import serializers as sz
from apps.marketing.feed import builder
from apps.marketing.providers import REGISTRY

STAFF = [RolePermission.for_roles("admin", "manager")]
PROBLEM = {"$ref": "#/components/schemas/Problem"}
IF_MATCH = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)


def problem(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


COMMON = {401: problem("UNAUTHENTICATED"), 403: problem("FORBIDDEN")}


def present(row) -> dict:
    return {
        "provider": row.provider,
        "enabled": row.enabled,
        "public_id": row.public_id,
        "extra": row.extra,
        "server_side_configured": REGISTRY[row.provider].server_side_configured(),
        "version": row.version,
    }


class PublicConfig(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = sz.PublicConfigSerializer
    pagination_class = None

    @extend_schema(
        operation_id="marketing_public_config",
        summary="Enabled tracking providers' public ids (cached 60s)",
        responses={200: sz.PublicConfigSerializer},
    )
    def get(self, request):
        response = Response({"providers": contracts.public_config()})
        response["Cache-Control"] = "public, max-age=60"
        return response


class ProviderList(GenericAPIView):
    permission_classes = STAFF
    serializer_class = sz.ProviderSerializer
    pagination_class = None

    @extend_schema(
        operation_id="marketing_providers_list",
        summary="All tracking providers (staff)",
        responses={200: sz.ProviderSerializer(many=True), **COMMON},
    )
    def get(self, request):
        return Response([present(r) for r in services.list_providers()])


class ProviderDetail(GenericAPIView):
    permission_classes = STAFF
    serializer_class = sz.ProviderSerializer
    pagination_class = None

    @extend_schema(
        operation_id="marketing_providers_update",
        summary="Edit a tracking provider (staff)",
        request=sz.ProviderPatchSerializer,
        parameters=[IF_MATCH],
        responses={
            200: sz.ProviderSerializer,
            400: problem("VALIDATION_ERROR, TRACKING_PUBLIC_ID_INVALID"),
            404: problem("TRACKING_PROVIDER_NOT_FOUND"),
            412: problem("VERSION_CONFLICT"),
            428: problem("IF_MATCH_REQUIRED"),
            **COMMON,
        },
    )
    def patch(self, request, provider):
        version = require_if_match(request)
        if provider not in REGISTRY:
            raise ApiError("TRACKING_PROVIDER_NOT_FOUND", 404, "Unknown tracking provider.")
        s = sz.ProviderPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = services.update_provider(request.actor, provider, version, dict(s.validated_data))
        return Response(present(row), headers={"ETag": etag(row.version)})


FEED_CACHE = "public, max-age=3600"


def _feed_base_url() -> str:
    base = (settings.MARKETING_FEED_STOREFRONT_URL or "").strip().rstrip("/")
    if not base:
        raise ApiError(
            "FEED_NOT_CONFIGURED",
            503,
            "Set MARKETING_FEED_STOREFRONT_URL to publish product feeds.",
        )
    return base


class GoogleFeed(APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(
        operation_id="marketing_feed_google",
        summary="Google Merchant Center product feed (RSS 2.0, public, cached 1h)",
        responses={(200, "application/xml"): OpenApiTypes.STR, 503: problem("FEED_NOT_CONFIGURED")},
    )
    def get(self, request):
        base = _feed_base_url()
        body = builder.render_google(builder.build_rows(base), base)
        response = HttpResponse(body, content_type="application/xml; charset=utf-8")
        response["Cache-Control"] = FEED_CACHE
        return response


class MetaFeed(APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(
        operation_id="marketing_feed_meta",
        summary="Meta Catalog product feed (CSV, public, cached 1h)",
        responses={(200, "text/csv"): OpenApiTypes.STR, 503: problem("FEED_NOT_CONFIGURED")},
    )
    def get(self, request):
        base = _feed_base_url()
        response = HttpResponse(
            builder.render_meta(builder.build_rows(base)), content_type="text/csv; charset=utf-8"
        )
        response["Cache-Control"] = FEED_CACHE
        return response


class FeedStatus(APIView):
    permission_classes = STAFF

    @extend_schema(
        operation_id="marketing_feed_status",
        summary="Feed health: items included, in stock, and why some are skipped",
        responses=sz.FeedStatusSerializer,
    )
    def get(self, request):
        configured = bool((settings.MARKETING_FEED_STOREFRONT_URL or "").strip())
        return Response(sz.FeedStatusSerializer(builder.status(configured)).data)
