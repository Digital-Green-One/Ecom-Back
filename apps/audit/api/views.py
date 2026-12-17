"""Read-only audit log viewer (admin only), newest first."""

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.generics import GenericAPIView

from apps.audit import selectors
from apps.audit.api import serializers as sz
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query

PROBLEM = {"$ref": "#/components/schemas/Problem"}


class _Pagination(DefaultCursorPagination):
    ordering = "-at"


class AuditLogListView(GenericAPIView):
    permission_classes = [RolePermission.for_roles("admin")]
    serializer_class = sz.AuditLogSerializer
    pagination_class = _Pagination

    @extend_schema(
        operation_id="audit_logs_list",
        summary="Audit log, newest first (admin)",
        parameters=[sz.AuditQuerySerializer],
        responses={
            200: sz.AuditLogSerializer(many=True),
            400: OpenApiResponse(response=PROBLEM, description="INVALID_FILTER"),
            401: OpenApiResponse(response=PROBLEM, description="UNAUTHENTICATED"),
            403: OpenApiResponse(response=PROBLEM, description="FORBIDDEN"),
        },
    )
    def get(self, request):
        p = parse_query(request, sz.AuditQuerySerializer)
        actor = p.get("actor_id")
        rows = self.paginate_queryset(
            selectors.list_logs(
                p.get("entity_type"),
                p.get("entity_id"),
                str(actor) if actor else None,
                p.get("action"),
            )  # fmt: skip
        )
        return self.get_paginated_response(sz.AuditLogSerializer(rows, many=True).data)
