"""Documents API. Staff only; what a staff member sees is decided by the document's visibility
(private / all staff / chosen roles / one store) and a document outside that scope is a 404. The
file bytes are only ever served as a download (attachment, nosniff, sandboxed)."""

from urllib.parse import quote

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from apps.documents import selectors, services
from apps.documents.api import serializers as sz
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query

STAFF = RolePermission.for_roles(*selectors.STAFF_ROLES)
UPLOAD = RolePermission.for_roles(*selectors.UPLOAD_ROLES)
PROBLEM = {"$ref": "#/components/schemas/Problem"}
IF_MATCH = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)


def problem(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


COMMON = {401: problem("UNAUTHENTICATED"), 403: problem("FORBIDDEN")}
DISABLED = {503: problem("DOCUMENTS_DISABLED")}
NOT_FOUND = {404: problem("DOCUMENT_NOT_FOUND")}


def present(actor, doc, detail: bool = False) -> dict:
    data = {
        "id": doc.pk,
        "title": doc.title,
        "kind": doc.kind,
        "tags": selectors.tags_of(doc),
        "owner_id": doc.owner_id,
        "visibility": doc.visibility,
        "allowed_roles": selectors.roles_of(doc),
        "store_id": doc.store_id,
        "original_name": doc.original_name,
        "content_type": doc.content_type,
        "size": doc.size,
        "storage_backend": doc.storage_backend,
        "status": doc.status,
        "status_detail": doc.status_detail,
        "attempts": doc.attempts,
        "page_count": doc.page_count,
        "text_chars": doc.text_chars,
        "processed_at": doc.processed_at,
        "can_manage": selectors.can_manage(actor, doc),
        "version": doc.version,
        "created_at": doc.created_at,
        "updated_at": doc.updated_at,
    }
    if detail:
        data["text_preview"], data["text_truncated"] = selectors.preview(doc)
    return data


class _Newest(DefaultCursorPagination):
    ordering = ("-created_at", "-id")


class Base(GenericAPIView):
    permission_classes = [STAFF]
    pagination_class = None
    require_enabled = True

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)  # authentication + role first (401/403)
        if self.require_enabled:
            selectors.require_enabled()


class StatusView(Base):
    require_enabled = False  # the UI needs this answer exactly when the feature is off
    serializer_class = sz.DocumentStatusSerializer

    @extend_schema(
        operation_id="documents_status",
        summary="Whether documents are enabled, the storage backend and OCR state",
        responses={200: sz.DocumentStatusSerializer, **COMMON},
    )
    def get(self, request):
        return Response(sz.DocumentStatusSerializer(selectors.system_status(request.actor)).data)


class DocumentsView(Base):
    serializer_class = sz.DocumentSerializer
    pagination_class = _Newest
    parser_classes = [MultiPartParser, FormParser]

    def get_permissions(self):
        return [(UPLOAD if self.request.method == "POST" else STAFF)()]

    @extend_schema(
        operation_id="documents_list",
        summary="Documents you may see, newest first",
        parameters=[sz.DocumentQuerySerializer],
        responses={
            200: sz.DocumentSerializer(many=True),
            400: problem("INVALID_FILTER"),
            **DISABLED,
            **COMMON,
        },
    )
    def get(self, request):
        p = parse_query(request, sz.DocumentQuerySerializer)
        rows = selectors.listing(
            request.actor, p.get("kind"), p.get("status"), p.get("tag"), p.get("mine", False)
        )
        page = self.paginate_queryset(rows)
        data = [present(request.actor, d) for d in page]
        return self.get_paginated_response(sz.DocumentSerializer(data, many=True).data)

    @extend_schema(
        operation_id="documents_upload",
        summary="Upload a PDF, DOCX, XLSX, CSV, PNG or JPEG (type decided by content)",
        request={"multipart/form-data": sz.DocumentUploadSerializer},
        responses={
            201: sz.DocumentSerializer,
            400: problem("VALIDATION_ERROR, DOCUMENT_EMPTY, DOCUMENT_FILE_INVALID"),
            409: problem("DOCUMENT_DUPLICATE (existing_id when visible to you)"),
            413: problem("DOCUMENT_TOO_LARGE"),
            415: problem("DOCUMENT_TYPE_UNSUPPORTED"),
            502: problem("DOCUMENT_STORAGE_ERROR"),
            503: problem("DOCUMENTS_DISABLED, DOCUMENT_STORAGE_NOT_CONFIGURED"),
            **COMMON,
        },
    )
    def post(self, request):
        s = sz.DocumentUploadSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        doc = services.upload(
            request.actor,
            v["file"],
            v["title"],
            v["kind"],
            v.get("tags", []),
            v["visibility"],
            v.get("allowed_roles", []),
            v["store_id"],
        )
        return Response(
            sz.DocumentSerializer(present(request.actor, doc)).data,
            status=status.HTTP_201_CREATED,
            headers={"ETag": etag(doc.version)},
        )


class SearchView(Base):
    serializer_class = sz.DocumentSearchSerializer

    @extend_schema(
        operation_id="documents_search",
        summary="Full-text search over titles, tags and extracted text (ranked, with snippets)",
        parameters=[sz.DocumentSearchQuerySerializer],
        responses={
            200: sz.DocumentSearchSerializer,
            400: problem("INVALID_FILTER"),
            **DISABLED,
            **COMMON,
        },
    )
    def get(self, request):
        p = parse_query(request, sz.DocumentSearchQuerySerializer)
        found = selectors.search_documents(request.actor, p["q"], p.get("kind"), p["limit"])
        body = {
            "results": [
                {
                    "document": present(request.actor, r.document),
                    "snippet": r.snippet,
                    "score": r.score,
                }
                for r in found
            ]
        }
        return Response(sz.DocumentSearchSerializer(body).data)


class DocumentDetailView(Base):
    serializer_class = sz.DocumentDetailSerializer

    @extend_schema(
        operation_id="documents_read",
        summary="One document with an extracted-text preview",
        responses={200: sz.DocumentDetailSerializer, **NOT_FOUND, **DISABLED, **COMMON},
    )
    def get(self, request, document_id):
        doc = services.get(request.actor, document_id)
        return Response(
            sz.DocumentDetailSerializer(present(request.actor, doc, detail=True)).data,
            headers={"ETag": etag(doc.version)},
        )

    @extend_schema(
        operation_id="documents_update",
        summary="Edit title, kind, tags or visibility (uploader, manager, admin)",
        request=sz.DocumentPatchSerializer,
        parameters=[IF_MATCH],
        responses={
            200: sz.DocumentSerializer,
            400: problem("VALIDATION_ERROR"),
            412: problem("VERSION_CONFLICT"),
            428: problem("IF_MATCH_REQUIRED"),
            **NOT_FOUND,
            **DISABLED,
            **COMMON,
        },
    )
    def patch(self, request, document_id):
        version = require_if_match(request)
        s = sz.DocumentPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        doc = services.update(request.actor, document_id, version, dict(s.validated_data))
        return Response(
            sz.DocumentSerializer(present(request.actor, doc)).data,
            headers={"ETag": etag(doc.version)},
        )

    @extend_schema(
        operation_id="documents_delete",
        summary="Soft delete: gone from lists and search at once, bytes purged after retention",
        responses={204: OpenApiResponse(description="Deleted"), **NOT_FOUND, **DISABLED, **COMMON},
    )
    def delete(self, request, document_id):
        services.soft_delete(request.actor, document_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _content_disposition(name: str) -> str:
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in name)
    return f"attachment; filename=\"{ascii_name or 'document'}\"; filename*=UTF-8''{quote(name)}"


class DownloadView(Base):
    serializer_class = sz.DocumentSerializer

    @extend_schema(
        operation_id="documents_download",
        summary="Download the original file (always as an attachment; audited)",
        responses={
            (200, "application/octet-stream"): OpenApiTypes.BINARY,
            **NOT_FOUND,
            502: problem("DOCUMENT_STORAGE_ERROR"),
            **DISABLED,
            **COMMON,
        },
    )
    def get(self, request, document_id):
        doc, data = services.read_content(request.actor, document_id)
        response = HttpResponse(data, content_type=doc.content_type)
        response["Content-Disposition"] = _content_disposition(doc.original_name)
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "sandbox; default-src 'none'"
        response["Cache-Control"] = "private, no-store"
        return response


class ReprocessView(Base):
    serializer_class = sz.DocumentSerializer

    @extend_schema(
        operation_id="documents_reprocess",
        summary="Run text extraction / OCR again (uploader, manager, admin)",
        request=None,
        responses={202: sz.DocumentSerializer, **NOT_FOUND, **DISABLED, **COMMON},
    )
    def post(self, request, document_id):
        doc = services.reprocess(request.actor, document_id)
        return Response(
            sz.DocumentSerializer(present(request.actor, doc)).data,
            status=status.HTTP_202_ACCEPTED,
        )
