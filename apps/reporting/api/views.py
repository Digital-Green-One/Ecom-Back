"""Reporting API: manager, finance and admin only; read-only; GET only."""

from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.reporting import selectors
from apps.reporting.api import serializers as sz

PROBLEM = {"$ref": "#/components/schemas/Problem"}
NAME = OpenApiParameter("name", str, OpenApiParameter.PATH, enum=sorted(selectors.REPORTS))
ERR = {
    400: OpenApiResponse(response=PROBLEM, description="INVALID_FILTER"),
    401: OpenApiResponse(response=PROBLEM, description="UNAUTHENTICATED"),
    403: OpenApiResponse(response=PROBLEM, description="FORBIDDEN"),
    404: OpenApiResponse(response=PROBLEM, description="REPORT_NOT_FOUND"),
}


class Base(GenericAPIView):
    permission_classes = [RolePermission.for_roles("admin", "manager", "finance")]
    pagination_class = None
    serializer_class = sz.ReportSerializer

    def _run(self, request, name):
        q = parse_query(request, sz.ReportQuerySerializer)
        return selectors.run(
            name, q.get("start"), q.get("end"), q.get("limit", 20), q.get("threshold", 5)
        )


class DashboardView(Base):
    serializer_class = sz.DashboardSerializer

    @extend_schema(
        operation_id="reporting_dashboard",
        summary="Dashboard summary (last 30 days by default)",
        parameters=[sz.ReportQuerySerializer],
        responses={200: sz.DashboardSerializer, **{c: ERR[c] for c in (400, 401, 403)}},
    )
    def get(self, request):
        q = parse_query(request, sz.ReportQuerySerializer)
        return Response(selectors.dashboard(q.get("start"), q.get("end")))


class ReportView(Base):
    @extend_schema(
        operation_id="reporting_report",
        summary="Run one report",
        parameters=[NAME, sz.ReportQuerySerializer],
        responses={200: sz.ReportSerializer, **ERR},
    )
    def get(self, request, name):
        return Response(self._run(request, name))


class ReportExportView(Base):
    @extend_schema(
        operation_id="reporting_report_export",
        summary="Export one report as CSV",
        parameters=[NAME, sz.ReportQuerySerializer],
        responses={200: OpenApiResponse(response=str, description="text/csv"), **ERR},
    )
    def get(self, request, name):
        result = self._run(request, name)
        response = HttpResponse(selectors.to_csv(result), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}-{result["start"]}.csv"'
        response["Cache-Control"] = "private, no-store"
        return response
