"""Content API. Public: list published pages/banners/FAQ and a page by slug. Staff (manager,
admin): list everything, create, and PATCH with If-Match (428 absent, 412 stale)."""

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.content import selectors, services
from apps.content.api.serializers import SERIALIZERS, PageSerializer
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.permissions import RolePermission
from apps.kernel.errors import ApiError

WRITERS = [RolePermission.for_roles("manager", "admin")]
PROBLEM = {"$ref": "#/components/schemas/Problem"}
IF_MATCH = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)


def problem(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


def make_views(key: str):
    ser = SERIALIZERS[key]
    name = key.title()

    class PublicList(GenericAPIView):
        permission_classes = [AllowAny]
        authentication_classes: list = []
        serializer_class = ser
        pagination_class = None

        @extend_schema(
            operation_id=f"content_{key}_public_list",
            summary=f"Published {key}",
            responses={200: ser(many=True)},
        )
        def get(self, request):
            return Response(ser(selectors.public(key)[:200], many=True).data)

    class AdminList(GenericAPIView):
        permission_classes = WRITERS
        serializer_class = ser

        @extend_schema(
            operation_id=f"content_{key}_admin_list",
            summary=f"All {key} (staff)",
            responses={
                200: ser(many=True),
                401: problem("UNAUTHENTICATED"),
                403: problem("FORBIDDEN"),
            },
        )
        def get(self, request):
            rows = self.paginate_queryset(selectors.admin(key))
            return self.get_paginated_response(ser(rows, many=True).data)

        @extend_schema(
            operation_id=f"content_{key}_create",
            summary=f"Create ({key})",
            request=ser,
            responses={
                201: ser,
                400: problem("VALIDATION_ERROR"),
                401: problem("UNAUTHENTICATED"),
                403: problem("FORBIDDEN"),
                409: problem("CONTENT_SLUG_EXISTS"),
            },
        )
        def post(self, request):
            s = ser(data=request.data)
            s.is_valid(raise_exception=True)
            row = services.create(request.actor, key, dict(s.validated_data))
            return Response(
                ser(row).data, status=status.HTTP_201_CREATED, headers={"ETag": etag(row.version)}
            )

    class AdminDetail(GenericAPIView):
        permission_classes = WRITERS
        serializer_class = ser
        pagination_class = None

        @extend_schema(
            operation_id=f"content_{key}_update",
            summary=f"Edit ({key})",
            request=ser(partial=True),
            parameters=[IF_MATCH],
            responses={
                200: ser,
                400: problem("VALIDATION_ERROR"),
                401: problem("UNAUTHENTICATED"),
                403: problem("FORBIDDEN"),
                404: problem("CONTENT_NOT_FOUND"),
                409: problem("CONTENT_SLUG_EXISTS"),
                412: problem("VERSION_CONFLICT"),
                428: problem("IF_MATCH_REQUIRED"),
            },
        )
        def patch(self, request, pk):
            version = require_if_match(request)
            s = ser(data=request.data, partial=True)
            s.is_valid(raise_exception=True)
            row = services.update(request.actor, key, pk, version, dict(s.validated_data))
            return Response(ser(row).data, headers={"ETag": etag(row.version)})

        @extend_schema(
            operation_id=f"content_{key}_delete",
            summary=f"Delete ({key})",
            responses={
                204: OpenApiResponse(description="Deleted."),
                401: problem("UNAUTHENTICATED"),
                403: problem("FORBIDDEN"),
                404: problem("CONTENT_NOT_FOUND"),
            },
        )
        def delete(self, request, pk):
            services.delete(request.actor, key, pk)
            return Response(status=status.HTTP_204_NO_CONTENT)

    for cls, label in ((PublicList, "Public"), (AdminList, "Admin"), (AdminDetail, "Detail")):
        cls.__name__ = cls.__qualname__ = f"{name}{label}"
    return PublicList, AdminList, AdminDetail


class PageBySlug(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = PageSerializer
    pagination_class = None

    @extend_schema(
        operation_id="content_pages_by_slug",
        summary="A published page by slug",
        responses={200: PageSerializer, 404: problem("CONTENT_NOT_FOUND")},
    )
    def get(self, request, slug):
        page = selectors.get("pages", slug=slug, only_public=True)
        if page is None:
            raise ApiError("CONTENT_NOT_FOUND", 404, "Page not found.")
        return Response(PageSerializer(page).data)
