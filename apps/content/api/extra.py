"""Content API, part 2: blog reads, collections, and system settings.

Public: published posts (paged, without body) and one by slug, published collections, the public
subset of system settings. Staff (manager, admin): collection CRUD with If-Match (428 absent, 412
stale); admin lists and edits every setting (admin only, audited).
"""

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.content import selectors, services
from apps.content.api import serializers as sz
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError

WRITERS = [RolePermission.for_roles("manager", "admin")]
SETTINGS_EDITORS = [RolePermission.for_roles("admin")]
PROBLEM = {"$ref": "#/components/schemas/Problem"}
IF_MATCH = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)


def problem(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


STAFF = {401: problem("UNAUTHENTICATED"), 403: problem("FORBIDDEN")}


class PostsPagination(DefaultCursorPagination):
    ordering = ("-published_at", "-id")


class PostList(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = sz.PostSummarySerializer
    pagination_class = PostsPagination

    @extend_schema(
        operation_id="content_posts_public_list",
        summary="Published blog posts, newest first (summaries, no body)",
        parameters=[sz.PostQuerySerializer],
        responses={200: sz.PostSummarySerializer(many=True), 400: problem("INVALID_FILTER")},
    )
    def get(self, request):
        p = parse_query(request, sz.PostQuerySerializer)
        rows = self.paginate_queryset(selectors.public_posts(p.get("category"), p.get("tag")))
        return self.get_paginated_response(sz.PostSummarySerializer(rows, many=True).data)


class PostBySlug(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = sz.PostSerializer
    pagination_class = None

    @extend_schema(
        operation_id="content_posts_by_slug",
        summary="A published blog post by slug",
        responses={200: sz.PostSerializer, 404: problem("CONTENT_NOT_FOUND")},
    )
    def get(self, request, slug):
        post = selectors.get("posts", slug=slug, only_public=True)
        if post is None:
            raise ApiError("CONTENT_NOT_FOUND", 404, "Post not found.")
        return Response(sz.PostSerializer(post).data)


def _collection_data(row) -> dict:
    return {**vars(row), "items": list(row.items.all())}


class CollectionPublicList(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = sz.CollectionSerializer
    pagination_class = None

    @extend_schema(
        operation_id="content_collections_public_list",
        summary="Published collections with their items",
        parameters=[sz.CollectionQuerySerializer],
        responses={200: sz.CollectionSerializer(many=True), 400: problem("INVALID_FILTER")},
    )
    def get(self, request):
        p = parse_query(request, sz.CollectionQuerySerializer)
        rows = selectors.collections(True, p.get("kind"))[:100]
        return Response(
            sz.CollectionSerializer([_collection_data(r) for r in rows], many=True).data
        )


class CollectionBySlug(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = sz.CollectionSerializer
    pagination_class = None

    @extend_schema(
        operation_id="content_collections_by_slug",
        summary="A published collection by slug",
        responses={200: sz.CollectionSerializer, 404: problem("CONTENT_NOT_FOUND")},
    )
    def get(self, request, slug):
        row = selectors.collection(slug=slug, only_public=True)
        if row is None:
            raise ApiError("CONTENT_NOT_FOUND", 404, "Collection not found.")
        return Response(sz.CollectionSerializer(_collection_data(row)).data)


class CollectionAdminList(GenericAPIView):
    permission_classes = WRITERS
    serializer_class = sz.CollectionSerializer

    @extend_schema(
        operation_id="content_collections_admin_list",
        summary="All collections (staff)",
        responses={200: sz.CollectionSerializer(many=True), **STAFF},
    )
    def get(self, request):
        rows = self.paginate_queryset(selectors.collections(False))
        data = [_collection_data(r) for r in rows]
        return self.get_paginated_response(sz.CollectionSerializer(data, many=True).data)

    @extend_schema(
        operation_id="content_collections_create",
        summary="Create a collection (staff)",
        request=sz.CollectionSerializer,
        responses={
            201: sz.CollectionSerializer,
            400: problem("VALIDATION_ERROR"),
            409: problem("CONTENT_SLUG_EXISTS"),
            **STAFF,
        },
    )
    def post(self, request):
        s = sz.CollectionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = services.create_collection(request.actor, dict(s.validated_data))
        return Response(
            sz.CollectionSerializer(_collection_data(row)).data,
            status=status.HTTP_201_CREATED,
            headers={"ETag": etag(row.version)},
        )


class CollectionAdminDetail(GenericAPIView):
    permission_classes = WRITERS
    serializer_class = sz.CollectionSerializer
    pagination_class = None

    @extend_schema(
        operation_id="content_collections_update",
        summary="Edit a collection; `items`, when sent, replaces the whole list (staff)",
        request=sz.CollectionSerializer(partial=True),
        parameters=[IF_MATCH],
        responses={
            200: sz.CollectionSerializer,
            400: problem("VALIDATION_ERROR"),
            404: problem("CONTENT_NOT_FOUND"),
            409: problem("CONTENT_SLUG_EXISTS"),
            412: problem("VERSION_CONFLICT"),
            428: problem("IF_MATCH_REQUIRED"),
            **STAFF,
        },
    )
    def patch(self, request, pk):
        version = require_if_match(request)
        s = sz.CollectionSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        row = services.update_collection(request.actor, pk, version, dict(s.validated_data))
        return Response(
            sz.CollectionSerializer(_collection_data(row)).data,
            headers={"ETag": etag(row.version)},
        )

    @extend_schema(
        operation_id="content_collections_delete",
        summary="Delete a collection (staff)",
        responses={
            204: OpenApiResponse(description="Deleted."),
            404: problem("CONTENT_NOT_FOUND"),
            **STAFF,
        },
    )
    def delete(self, request, pk):
        services.delete_collection(request.actor, pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PublicSettings(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = sz.PublicSettingsSerializer
    pagination_class = None

    @extend_schema(
        operation_id="settings_public",
        summary="Public site settings (name, contact, social, notices); no sign-in needed",
        responses={200: sz.PublicSettingsSerializer},
    )
    def get(self, request):
        return Response(
            {"values": selectors.public_settings()}, headers={"Cache-Control": "public, max-age=30"}
        )


class AdminSettings(GenericAPIView):
    permission_classes = [RolePermission.for_roles("admin", "manager")]
    serializer_class = sz.SettingSerializer
    pagination_class = None

    @extend_schema(
        operation_id="settings_admin_list",
        summary="Every system setting with its type, default and visibility (admin, manager)",
        responses={200: sz.SettingSerializer(many=True), **STAFF},
    )
    def get(self, request):
        return Response(sz.SettingSerializer(selectors.all_settings(), many=True).data)

    @extend_schema(
        operation_id="settings_admin_update",
        summary="Change settings by key; all or nothing, audited (admin only)",
        request=sz.SettingsPatchSerializer,
        responses={
            200: sz.SettingSerializer(many=True),
            400: problem("VALIDATION_ERROR, SETTING_INVALID"),
            404: problem("SETTING_NOT_FOUND"),
            **STAFF,
        },
    )
    def patch(self, request):
        if not request.actor.has_role("admin"):
            raise ApiError("FORBIDDEN", 403, "Only an admin can change settings.")
        s = sz.SettingsPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.update_settings(request.actor, s.validated_data["values"])
        return Response(sz.SettingSerializer(selectors.all_settings(), many=True).data)
