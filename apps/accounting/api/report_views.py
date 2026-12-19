"""General ledger and balance sheet endpoints (finance and admin only, read-only)."""

from datetime import date

from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.response import Response

from apps.accounting import ledger_reports as lr
from apps.accounting.api import report_serializers as rs
from apps.accounting.api.views import Base, problems
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError

FORMAT = OpenApiParameter("format", str, enum=["csv"], description="`csv` downloads a file.")
PAGE_SIZE = OpenApiParameter("page_size", int, description="Lines per page, 1-100 (default 25).")
CURSOR = OpenApiParameter("cursor", str, description="Opaque cursor from `next`.")
CSV_OK = {"text/csv": {"type": "string"}}


class _IgnoreFormat(DefaultContentNegotiation):
    """`?format=` is ours here, not DRF's renderer override."""

    def select_renderer(self, request, renderers, format_suffix=None):
        return renderers[0], renderers[0].media_type


def _wants_csv(request) -> bool:
    fmt = request.query_params.get("format")
    if fmt not in (None, "", "csv", "json"):
        raise ApiError("INVALID_FILTER", 400, "format must be csv.")
    return fmt == "csv"


def _csv_response(text: str, name: str) -> HttpResponse:
    resp = HttpResponse(text, content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    resp["Cache-Control"] = "private, no-store"
    return resp


def _query(request, serializer):
    # `format` is parsed by us; hide it from the strict parser.
    class Strict(serializer):
        format = rs.serializers.CharField(required=False)

    return parse_query(request, Strict)


class GeneralLedgerView(Base):
    serializer_class = rs.GeneralLedgerSerializer
    content_negotiation_class = _IgnoreFormat

    @extend_schema(
        operation_id="accounting_general_ledger",
        summary="General ledger for one account (headers aggregate descendants)",
        parameters=[rs.LedgerQuerySerializer, FORMAT, PAGE_SIZE, CURSOR],
        responses={200: rs.GeneralLedgerSerializer, **problems(400, 401, 403, 404)},
    )
    def get(self, request):
        q = _query(request, rs.LedgerQuerySerializer)
        csv_out = _wants_csv(request)
        acct = lr.resolve_account(q["account"])
        try:
            size = int(request.query_params.get("page_size") or lr.PAGE)
        except ValueError:
            raise ApiError("INVALID_FILTER", 400, "Invalid page_size.") from None
        size = max(1, min(size, lr.MAX_PAGE))
        data = lr.general_ledger(
            acct,
            q.get("from"),
            q.get("to"),
            request.query_params.get("cursor"),
            None if csv_out else size,
        )
        if csv_out:
            return _csv_response(lr.general_ledger_csv(data), f"general-ledger-{acct.code}")
        data["account"] = {
            "id": acct.pk,
            "code": acct.code,
            "name": acct.name,
            "type": acct.type,
            "normal_side": acct.normal_side,
            "is_postable": acct.is_postable,
        }
        return Response(rs.GeneralLedgerSerializer(data).data)


class BalanceSheetView(Base):
    serializer_class = rs.BalanceSheetSerializer
    content_negotiation_class = _IgnoreFormat

    @extend_schema(
        operation_id="accounting_balance_sheet",
        summary="Balance sheet as of a date, with current-period earnings",
        parameters=[rs.BalanceSheetQuerySerializer, FORMAT],
        responses={200: rs.BalanceSheetSerializer, **problems(400, 401, 403)},
    )
    def get(self, request):
        q = _query(request, rs.BalanceSheetQuerySerializer)
        csv_out = _wants_csv(request)
        data = lr.balance_sheet(q.get("as_of") or date.today())
        if csv_out:
            return _csv_response(lr.balance_sheet_csv(data), f"balance-sheet-{data['as_of']}")
        return Response(rs.BalanceSheetSerializer(data).data)
