"""Accounting API: finance and admin only. Reports are read-only selectors; every write is audited
and the manual journal/reversal/payroll endpoints are idempotent or naturally unique."""

from datetime import date

from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from apps.accounting import periods, selectors, services, tax
from apps.accounting.api import serializers as sz
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError

PERM = [RolePermission.for_roles("admin", "finance")]
PROBLEM = {"$ref": "#/components/schemas/Problem"}
KEY = OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True)
IF_MATCH = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)
CODES = {
    400: (
        "VALIDATION_ERROR, UNBALANCED_ENTRY, INVALID_LINE, ACCOUNT_NOT_FOUND, "
        "ACCOUNT_NOT_POSTABLE, INVALID_SYSTEM_ROLE, INVALID_FILTER, TAX_KIND_MISMATCH, "
        "TAX_CODE_NOT_VALID, INVALID_TAX_ACCOUNT, INVALID_POSTING_RULE, POSTING_RULE_UNBALANCED, "
        "INVALID_PREVIEW_PAYLOAD"
    ),
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "ENTRY_NOT_FOUND, VENDOR_NOT_FOUND, ACCOUNT_NOT_FOUND, EMPLOYEE_NOT_FOUND, "
    "FISCAL_YEAR_NOT_FOUND, PERIOD_NOT_FOUND, TAX_CODE_NOT_FOUND, POSTING_RULE_NOT_FOUND",
    409: (
        "ENTRY_ALREADY_REVERSED, PAYROLL_ALREADY_RUN, ACCOUNT_CODE_EXISTS, ACCOUNT_CYCLE, "
        "ACCOUNT_HAS_LINES, ACCOUNT_HAS_CHILDREN, PARENT_NOT_HEADER, ACCOUNT_TYPE_MISMATCH, "
        "ACCOUNT_TOO_DEEP, SYSTEM_ROLE_TAKEN, ACCOUNT_IN_USE_BY_ROLE, ROLE_NEEDS_POSTABLE, "
        "IDEMPOTENCY_CONFLICT, FISCAL_YEAR_OVERLAP, FISCAL_YEAR_EXISTS, FISCAL_YEAR_CLOSED, "
        "FISCAL_YEAR_OPEN, PERIOD_LOCKED, PERIOD_CLOSED, NO_FISCAL_YEAR, PERIOD_STATE_UNCHANGED, "
        "PERIOD_NOT_CLOSED, TAX_CODE_EXISTS, POSTING_RULE_EXISTS, POSTING_RULE_MISSING"
    ),
    412: "VERSION_CONFLICT",
    428: "IF_MATCH_REQUIRED",
}


def problems(*codes: int) -> dict:
    return {c: OpenApiResponse(response=PROBLEM, description=CODES[c]) for c in codes}


class Base(GenericAPIView):
    permission_classes = PERM
    pagination_class = None


def _range(request) -> tuple[date | None, date | None]:
    p = parse_query(request, sz.RangeQuerySerializer)
    return p.get("start"), p.get("end")


class AccountsView(Base):
    serializer_class = sz.AccountSerializer

    @extend_schema(
        operation_id="accounting_accounts_list",
        summary="Chart of accounts",
        responses={200: sz.AccountSerializer(many=True), **problems(401, 403)},
    )
    def get(self, request):
        return Response(sz.AccountSerializer(selectors.accounts(), many=True).data)

    @extend_schema(
        operation_id="accounting_accounts_create",
        summary="Add an account (leaf or header, optionally under a parent)",
        request=sz.AccountInSerializer,
        responses={201: sz.AccountSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request):
        s = sz.AccountInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        acct = services.create_account(
            request.actor,
            v["code"],
            v["name"],
            v["type"],
            parent_id=v["parent_id"],
            is_postable=v["is_postable"],
            system_role=v["system_role"],
        )
        return Response(sz.AccountSerializer(acct).data, status=status.HTTP_201_CREATED)


class AccountDetailView(Base):
    serializer_class = sz.AccountSerializer

    @extend_schema(
        operation_id="accounting_accounts_update",
        summary="Edit, re-parent or deactivate an account",
        request=sz.AccountPatchSerializer,
        parameters=[IF_MATCH],
        responses={200: sz.AccountSerializer, **problems(400, 401, 403, 404, 409, 412, 428)},
    )
    def patch(self, request, account_id):
        version = require_if_match(request)
        s = sz.AccountPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        acct = selectors.account(account_id)
        if acct is None:
            raise ApiError("ACCOUNT_NOT_FOUND", 404, "Account not found.")
        acct = services.update_account(request.actor, acct, version, dict(s.validated_data))
        return Response(sz.AccountSerializer(acct).data, headers={"ETag": etag(acct.version)})


class EntriesView(IdempotentMixin, Base):
    pagination_class = DefaultCursorPagination
    serializer_class = sz.JournalEntrySerializer

    @extend_schema(
        operation_id="accounting_entries_list",
        summary="Journal entries, newest first",
        parameters=[sz.RangeQuerySerializer],
        responses={200: sz.JournalEntrySerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        start, end = _range(request)
        rows = self.paginate_queryset(selectors.entries(start, end))
        return self.get_paginated_response(sz.JournalEntrySerializer(rows, many=True).data)

    @extend_schema(
        operation_id="accounting_entries_post",
        summary="Post a balanced manual entry (idempotent, audited)",
        request=sz.JournalEntryInSerializer,
        parameters=[KEY],
        responses={201: sz.JournalEntrySerializer, **problems(400, 401, 403, 409)},
    )
    def handle_idempotent(self, request):
        s = sz.JournalEntryInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        lines = [
            (ln["account"], ln["debit"], ln["credit"], ln["tax_code"], ln["tax_amount"])
            for ln in v["lines"]
        ]
        key = request.headers["Idempotency-Key"].strip()
        entry = services.post_manual(request.actor, lines, v["memo"], v["entry_date"], key)
        return Response(sz.JournalEntrySerializer(entry).data, status=status.HTTP_201_CREATED)


class ReversalView(Base):
    serializer_class = sz.JournalEntrySerializer

    @extend_schema(
        operation_id="accounting_entries_reverse",
        summary="Reverse a posted entry (posted entries are never edited)",
        request=sz.ReversalInSerializer,
        responses={201: sz.JournalEntrySerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, entry_id):
        s = sz.ReversalInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        entry = services.reverse_entry(
            request.actor, entry_id, s.validated_data["reason"], date.today()
        )
        return Response(sz.JournalEntrySerializer(entry).data, status=status.HTTP_201_CREATED)


def _list_create(name, model_qs, out, inp, create, *, summary):
    """Build a list/create view pair for a simple resource."""

    class View(Base):
        pagination_class = DefaultCursorPagination
        serializer_class = out

        @extend_schema(
            operation_id=f"accounting_{name}_list",
            summary=f"List {summary}",
            responses={200: out(many=True), **problems(401, 403)},
        )
        def get(self, request):
            rows = self.paginate_queryset(model_qs())
            return self.get_paginated_response(out(rows, many=True).data)

        @extend_schema(
            operation_id=f"accounting_{name}_create",
            summary=f"Record {summary}",
            request=inp,
            responses={201: out, **problems(400, 401, 403, 404, 409)},
        )
        def post(self, request):
            s = inp(data=request.data)
            s.is_valid(raise_exception=True)
            return Response(
                out(create(request, s.validated_data)).data, status=status.HTTP_201_CREATED
            )

    View.__name__ = View.__qualname__ = f"{name.title()}View"
    return View


VendorsView = _list_create(
    "vendors",
    selectors.vendors,
    sz.VendorSerializer,
    sz.VendorInSerializer,
    lambda r, v: services.create_vendor(r.actor, **v),
    summary="vendors",
)
ExpensesView = _list_create(
    "expenses",
    selectors.expenses,
    sz.ExpenseSerializer,
    sz.ExpenseInSerializer,
    lambda r, v: services.record_expense(
        r.actor, v["spent_on"], v["account"], v["amount"], v["vendor_id"], v["memo"], v["tax_code"]
    ),
    summary="an expense (Dr expense, Cr cash)",
)
PurchasesView = _list_create(
    "purchases",
    selectors.purchases,
    sz.PurchaseSerializer,
    sz.PurchaseInSerializer,
    lambda r, v: services.record_purchase(
        r.actor,
        v["vendor_id"],
        v["purchased_on"],
        v["total"],
        v["reference"],
        v["paid"],
        v["tax_code"],
    ),
    summary="a stock purchase",
)
EmployeesView = _list_create(
    "employees",
    selectors.employees,
    sz.EmployeeSerializer,
    sz.EmployeeInSerializer,
    lambda r, v: services.create_employee(r.actor, **v),
    summary="employees",
)


class EmployeeDetailView(Base):
    serializer_class = sz.EmployeeSerializer

    @extend_schema(
        operation_id="accounting_employees_update",
        summary="Edit an employee",
        request=sz.EmployeePatchSerializer,
        parameters=[IF_MATCH],
        responses={200: sz.EmployeeSerializer, **problems(400, 401, 403, 404, 412, 428)},
    )
    def patch(self, request, employee_id):
        version = require_if_match(request)
        s = sz.EmployeePatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        emp = selectors.employee(employee_id)
        if emp is None:
            raise ApiError("EMPLOYEE_NOT_FOUND", 404, "Employee not found.")
        emp = services.update_employee(request.actor, emp, version, dict(s.validated_data))
        return Response(sz.EmployeeSerializer(emp).data, headers={"ETag": etag(emp.version)})


class PayrollView(Base):
    pagination_class = DefaultCursorPagination
    serializer_class = sz.PayrollSerializer

    @extend_schema(
        operation_id="accounting_payroll_list",
        summary="Payroll runs",
        responses={200: sz.PayrollSerializer(many=True), **problems(401, 403)},
    )
    def get(self, request):
        rows = self.paginate_queryset(selectors.payroll_runs())
        return self.get_paginated_response(sz.PayrollSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="accounting_payroll_run",
        summary="Run payroll for a month (once per month; posts to the journal)",
        request=sz.PayrollInSerializer,
        responses={201: sz.PayrollSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        s = sz.PayrollInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        run = services.run_payroll(request.actor, v["month"], v.get("deductions"))
        return Response(sz.PayrollSerializer(run).data, status=status.HTTP_201_CREATED)


def _scope(request) -> tuple[date | None, date | None, date | None]:
    """(as_of date, start, end) of a period-aware report; a period or fiscal year wins."""
    q = parse_query(request, sz.PeriodQuerySerializer)
    if q.get("period_id"):
        p = selectors.period(q["period_id"])
        if p is None:
            raise ApiError("PERIOD_NOT_FOUND", 404, "Period not found.")
        return p.end_date, p.start_date, p.end_date
    if q.get("fiscal_year_id"):
        fy = selectors.fiscal_year(q["fiscal_year_id"])
        if fy is None:
            raise ApiError("FISCAL_YEAR_NOT_FOUND", 404, "Fiscal year not found.")
        return fy.end_date, fy.start_date, fy.end_date
    return q.get("date"), q.get("start"), q.get("end")


class TrialBalanceView(Base):
    serializer_class = sz.TrialBalanceSerializer

    @extend_schema(
        operation_id="accounting_trial_balance",
        summary="Trial balance as of a date, a period end or a fiscal year end",
        parameters=[sz.PeriodQuerySerializer],
        responses={200: sz.TrialBalanceSerializer, **problems(400, 401, 403, 404)},
    )
    def get(self, request):
        as_of, _, _ = _scope(request)
        return Response(
            sz.TrialBalanceSerializer(selectors.trial_balance(as_of or date.today())).data
        )


class ProfitLossView(Base):
    serializer_class = sz.ProfitLossSerializer

    @extend_schema(
        operation_id="accounting_profit_loss",
        summary="Profit and loss for a date range, a period or a fiscal year (closing entries "
        "are left out)",
        parameters=[sz.PeriodQuerySerializer],
        responses={200: sz.ProfitLossSerializer, **problems(400, 401, 403, 404)},
    )
    def get(self, request):
        as_of, start, end = _scope(request)
        end = end or as_of or date.today()
        return Response(
            sz.ProfitLossSerializer(
                selectors.profit_and_loss(start or end.replace(day=1), end)
            ).data
        )


class DailyCashView(Base):
    serializer_class = sz.DailyCashSerializer

    @extend_schema(
        operation_id="accounting_daily_cash",
        summary="Cash and gateway movement for a day",
        parameters=[sz.DateQuerySerializer],
        responses={200: sz.DailyCashSerializer, **problems(400, 401, 403)},
    )
    def get(self, request):
        day = parse_query(request, sz.DateQuerySerializer).get("date") or date.today()
        return Response(sz.DailyCashSerializer(selectors.daily_cash(day)).data)


class FiscalYearsView(Base):
    serializer_class = sz.FiscalYearSerializer

    @extend_schema(
        operation_id="accounting_fiscal_years_list",
        summary="Fiscal years with their monthly periods",
        responses={200: sz.FiscalYearSerializer(many=True), **problems(401, 403)},
    )
    def get(self, request):
        return Response(sz.FiscalYearSerializer(selectors.fiscal_years(), many=True).data)

    @extend_schema(
        operation_id="accounting_fiscal_years_create",
        summary="Create a fiscal year (monthly periods are generated, dates may not overlap)",
        request=sz.FiscalYearInSerializer,
        responses={201: sz.FiscalYearSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        s = sz.FiscalYearInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        fy = periods.create_fiscal_year(request.actor, v["name"], v["start_date"], v["end_date"])
        return Response(sz.FiscalYearSerializer(fy).data, status=status.HTTP_201_CREATED)


class FiscalYearCloseView(Base):
    serializer_class = sz.FiscalYearSerializer

    @extend_schema(
        operation_id="accounting_fiscal_years_close",
        summary="Year-end close: post the closing entry (revenue and expense to retained "
        "earnings) and close the year's periods",
        request=None,
        responses={200: sz.FiscalYearSerializer, **problems(401, 403, 404, 409)},
    )
    def post(self, request, year_id):
        fy = periods.close_fiscal_year(request.actor, year_id)
        return Response(sz.FiscalYearSerializer(fy).data)


class FiscalYearReopenView(Base):
    serializer_class = sz.FiscalYearSerializer
    permission_classes = [RolePermission.for_roles("admin")]

    @extend_schema(
        operation_id="accounting_fiscal_years_reopen",
        summary="Reopen a closed fiscal year (admin): reverses the closing entry",
        request=None,
        responses={200: sz.FiscalYearSerializer, **problems(401, 403, 404, 409)},
    )
    def post(self, request, year_id):
        fy = periods.reopen_fiscal_year(request.actor, year_id)
        return Response(sz.FiscalYearSerializer(fy).data)


def _period_view(action, summary, fn, roles=("admin", "finance")):
    class View(Base):
        serializer_class = sz.PeriodSerializer
        permission_classes = [RolePermission.for_roles(*roles)]

        @extend_schema(
            operation_id=f"accounting_periods_{action}",
            summary=summary,
            request=None,
            responses={200: sz.PeriodSerializer, **problems(401, 403, 404, 409, 412)},
        )
        def post(self, request, period_id):
            return Response(sz.PeriodSerializer(fn(request.actor, period_id)).data)

    View.__name__ = View.__qualname__ = f"Period{action.title()}View"
    return View


PeriodCloseView = _period_view(
    "close", "Close a period (no postings; events roll forward)", periods.close_period
)
PeriodReopenView = _period_view(
    "reopen", "Reopen a closed period (a locked one needs admin)", periods.reopen_period
)
PeriodLockView = _period_view(
    "lock", "Lock a closed period (admin only)", periods.lock_period, ("admin",)
)


class TaxCodesView(Base):
    serializer_class = sz.TaxCodeSerializer

    @extend_schema(
        operation_id="accounting_tax_codes_list",
        summary="Tax codes",
        responses={200: sz.TaxCodeSerializer(many=True), **problems(401, 403)},
    )
    def get(self, request):
        return Response(sz.TaxCodeSerializer(selectors.tax_codes(), many=True).data)

    @extend_schema(
        operation_id="accounting_tax_codes_create",
        summary="Add a tax code",
        request=sz.TaxCodeInSerializer,
        responses={201: sz.TaxCodeSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        s = sz.TaxCodeInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        tc = tax.create_tax_code(request.actor, **s.validated_data)
        return Response(sz.TaxCodeSerializer(tc).data, status=status.HTTP_201_CREATED)


class TaxCodeDetailView(Base):
    serializer_class = sz.TaxCodeSerializer

    @extend_schema(
        operation_id="accounting_tax_codes_update",
        summary="Edit or deactivate a tax code",
        request=sz.TaxCodePatchSerializer,
        parameters=[IF_MATCH],
        responses={200: sz.TaxCodeSerializer, **problems(400, 401, 403, 404, 412, 428)},
    )
    def patch(self, request, tax_code_id):
        version = require_if_match(request)
        s = sz.TaxCodePatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        tc = selectors.tax_code(tax_code_id)
        if tc is None:
            raise ApiError("TAX_CODE_NOT_FOUND, POSTING_RULE_NOT_FOUND", 404, "Tax code not found.")
        tc = tax.update_tax_code(request.actor, tc, version, dict(s.validated_data))
        return Response(sz.TaxCodeSerializer(tc).data, headers={"ETag": etag(tc.version)})


def _vat_range(request) -> tuple[date, date]:
    start, end = _range(request)
    end = end or date.today()
    return start or end.replace(day=1), end


class VatReturnView(Base):
    serializer_class = sz.VatReturnSerializer

    @extend_schema(
        operation_id="accounting_vat_return",
        summary="VAT return for a period: output VAT, input VAT, net payable, by tax code",
        parameters=[sz.RangeQuerySerializer],
        responses={200: sz.VatReturnSerializer, **problems(400, 401, 403)},
    )
    def get(self, request):
        return Response(sz.VatReturnSerializer(tax.vat_return(*_vat_range(request))).data)


class VatReturnCsvView(Base):
    @extend_schema(
        operation_id="accounting_vat_return_csv",
        summary="VAT return as CSV",
        parameters=[sz.RangeQuerySerializer],
        responses={200: {"text/csv": {"type": "string"}}, **problems(400, 401, 403)},
    )
    def get(self, request):
        r = tax.vat_return(*_vat_range(request))
        out = [["Code", "Name", "Kind", "Rate %", "Taxable", "VAT"]]
        out += [
            [x["code"], x["name"], x["kind"], x["rate"], x["taxable"], x["vat"]] for x in r["rows"]
        ]
        out += [
            ["", "Output VAT", "", "", "", r["output_vat"]],
            ["", "Input VAT", "", "", "", r["input_vat"]],
            ["", "Net VAT payable", "", "", "", r["net_payable"]],
        ]
        return csv_response(out, f"vat-return-{r['start']}-{r['end']}.csv")


def csv_response(rows, filename: str) -> HttpResponse:
    import csv
    import io

    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp
