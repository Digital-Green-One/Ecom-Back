"""Reporting API: manager, finance and admin only; read-only; GET only."""

from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework.generics import GenericAPIView
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.response import Response

from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError
from apps.reporting import performance, selectors, xlsx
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

    def _run(self, request, name, query=sz.ReportQuerySerializer):
        if name in selectors.REPORTS and not request.actor.has_role(*selectors.allowed_roles(name)):
            raise ApiError("FORBIDDEN", 403, "Your role may not run this report.")
        q = parse_query(request, query)
        self.query = q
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


class ReportListView(Base):
    serializer_class = sz.ReportInfoSerializer

    @extend_schema(
        operation_id="reporting_reports_list",
        summary="Reports your role may run, with the filters each one uses",
        responses={
            200: sz.ReportInfoSerializer(many=True),
            401: ERR[401],
            403: ERR[403],
        },
    )
    def get(self, request):
        return Response(selectors.catalogue(request.actor.roles))


class ReportView(Base):
    @extend_schema(
        operation_id="reporting_report",
        summary="Run one report",
        parameters=[NAME, sz.ReportQuerySerializer],
        responses={200: sz.ReportSerializer, **ERR},
    )
    def get(self, request, name):
        return Response(self._run(request, name))


class _IgnoreFormat(DefaultContentNegotiation):
    """`?format=` is ours here (csv|xlsx), not DRF's renderer override."""

    def select_renderer(self, request, renderers, format_suffix=None):
        return renderers[0], renderers[0].media_type


XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class ReportExportView(Base):
    content_negotiation_class = _IgnoreFormat

    @extend_schema(
        operation_id="reporting_report_export",
        summary="Export one report as CSV (default) or XLSX (`?format=xlsx`)",
        parameters=[NAME, sz.ReportExportQuerySerializer],
        responses={
            200: {
                "text/csv": {"type": "string"},
                XLSX_TYPE: {"type": "string", "format": "binary"},
            },
            **ERR,
        },
    )
    def get(self, request, name):
        result = self._run(request, name, sz.ReportExportQuerySerializer)
        stem = f"{name}-{result['start']}"
        if self.query.get("format") == "xlsx":
            response = HttpResponse(xlsx.to_xlsx(result), content_type=XLSX_TYPE)
            response["Content-Disposition"] = f'attachment; filename="{stem}.xlsx"'
        else:
            response = HttpResponse(
                selectors.to_csv(result), content_type="text/csv; charset=utf-8"
            )
            response["Content-Disposition"] = f'attachment; filename="{stem}.csv"'
        response["Cache-Control"] = "private, no-store"
        return response


class ProductPerformanceView(Base):
    serializer_class = sz.ProductPerformanceSerializer

    @extend_schema(
        operation_id="product_performance",
        summary="Sales, cost, profit, stock, price and cost history of one product's variants",
        parameters=[sz.PerformanceQuerySerializer],
        responses={
            200: sz.ProductPerformanceSerializer,
            **{c: ERR[c] for c in (400, 401, 403)},
            404: OpenApiResponse(response=PROBLEM, description="PRODUCT_NOT_FOUND"),
        },
    )
    def get(self, request, pk):
        q = parse_query(request, sz.PerformanceQuerySerializer)
        data = performance.product_performance(pk, q.get("start"), q.get("end"))
        return Response(sz.ProductPerformanceSerializer(data).data)
