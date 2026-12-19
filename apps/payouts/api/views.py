"""Payouts API.

Staff: admin and finance write (maker-checker enforced in the service), manager reads. Customers
only see and create their own withdrawal requests (someone else's id is a 404). Every POST takes an
`Idempotency-Key`; a replay returns the first response. Uploads are CSV or XLSX (max 2 MB,
1000 rows); each upload endpoint has a dry-run twin that writes nothing.
"""

import hashlib

from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.payouts import selectors, services
from apps.payouts.api import serializers as sz

READ = RolePermission.for_roles(*selectors.STAFF_ROLES)
WRITE = RolePermission.for_roles(*services.FINANCE_ROLES)
CUSTOMER_OR_STAFF = RolePermission.for_roles("customer", *selectors.STAFF_ROLES)
PROBLEM = {"$ref": "#/components/schemas/Problem"}
KEY = OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True)
NOTE = "rate = BDT per 1 unit of the currency. Display only; all money is BDT."
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def problem(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


COMMON = {401: problem("UNAUTHENTICATED"), 403: problem("FORBIDDEN, PAYOUT_MAKER_CHECKER")}
NOT_FOUND = {404: problem("PAYOUT_BATCH_NOT_FOUND, PAYOUT_ITEM_NOT_FOUND, WITHDRAWAL_NOT_FOUND")}
CONFLICT = {409: problem("PAYOUT_BATCH_INVALID_STATE, PAYOUT_ITEM_NOT_PENDING, ...")}


def _batch_detail(batch) -> dict:
    data = dict(sz.PayoutBatchSerializer(batch).data)
    data["counts"] = selectors.item_counts(batch)
    data["items"] = [
        {**sz.PayoutItemSerializer(i).data, "withdrawal_id": i.withdrawal_id}
        for i in selectors.batch_items(batch)
    ]
    data["history"] = [
        {**sz.PayoutHistorySerializer(h).data, "item_id": h.item_id}
        for h in selectors.batch_history(batch)
    ]
    return data


def _batch_or_404(batch_id):
    batch = selectors.get_batch(batch_id)
    if batch is None:
        raise ApiError("PAYOUT_BATCH_NOT_FOUND", 404, "Payout batch not found.")
    return batch


def _upload(request, serializer_class):
    data = serializer_class(data=request.data)
    data.is_valid(raise_exception=True)
    f = data.validated_data["file"]
    return data.validated_data, f.name, f.read(services.files.MAX_UPLOAD_BYTES + 1)


class UploadIdempotency(IdempotentMixin):
    """Multipart bodies differ per request (random boundary): key a replay on the file and form
    fields instead, so a browser retry with the same Idempotency-Key replays the first result."""

    def idempotency_body(self, request) -> bytes:
        digest = hashlib.sha256()
        for name, value in sorted(request.data.items()):
            digest.update(name.encode() + b"\0")
            if hasattr(value, "read"):
                digest.update(value.name.encode() + b"\0")
                for chunk in value.chunks():
                    digest.update(chunk)
                value.seek(0)
            else:
                digest.update(str(value).encode())
            digest.update(b"\1")
        return digest.digest()


class Staff(GenericAPIView):
    pagination_class = None


class BatchesView(IdempotentMixin, GenericAPIView):
    def get_permissions(self):
        return [(READ if self.request.method == "GET" else WRITE)()]

    serializer_class = sz.PayoutBatchSerializer

    @extend_schema(
        operation_id="payouts_batches_list",
        summary="Payout batches, newest first",
        parameters=[sz.PayoutBatchQuerySerializer],
        responses={
            200: sz.PayoutBatchSerializer(many=True),
            400: problem("INVALID_FILTER"),
            **COMMON,
        },
    )
    def get(self, request):
        p = parse_query(request, sz.PayoutBatchQuerySerializer)
        rows = self.paginate_queryset(selectors.list_batches(p.get("status")))
        return self.get_paginated_response(sz.PayoutBatchSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="payouts_batches_create",
        summary="Create a draft batch from typed-in items (idempotent)",
        request=sz.PayoutBatchCreateSerializer,
        parameters=[KEY],
        responses={
            201: sz.PayoutBatchDetailSerializer,
            400: problem("VALIDATION_ERROR, IDEMPOTENCY_KEY_REQUIRED"),
            422: problem("PAYOUT_ITEMS_INVALID (errors: [{row, field, message}])"),
            **COMMON,
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        data = sz.PayoutBatchCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        items = services.validate_items([dict(i) for i in v["items"]])
        batch = services.create_batch(request.actor, v["name"], items, "manual", v["note"])
        return Response(_batch_detail(batch), status=status.HTTP_201_CREATED)


class BatchDetailView(Staff):
    permission_classes = [READ]
    serializer_class = sz.PayoutBatchDetailSerializer

    @extend_schema(
        operation_id="payouts_batches_read",
        summary="One batch with items, per-status counts and status history",
        responses={200: sz.PayoutBatchDetailSerializer, **NOT_FOUND, **COMMON},
    )
    def get(self, request, batch_id):
        return Response(_batch_detail(_batch_or_404(batch_id)))


class ImportPreviewView(Staff):
    permission_classes = [WRITE]
    parser_classes = [MultiPartParser, FormParser]
    serializer_class = sz.PayoutImportPreviewSerializer

    @extend_schema(
        operation_id="payouts_import_preview",
        summary="Dry run of a CSV/XLSX upload: parsed rows and row-level errors, nothing saved",
        request={"multipart/form-data": sz.PayoutUploadSerializer},
        responses={
            200: sz.PayoutImportPreviewSerializer,
            400: problem("PAYOUT_FILE_INVALID, PAYOUT_FILE_HEADER_INVALID, VALIDATION_ERROR"),
            413: problem("PAYOUT_FILE_TOO_LARGE"),
            415: problem("PAYOUT_FILE_UNSUPPORTED"),
            **COMMON,
        },
    )
    def post(self, request):
        _, name, content = _upload(request, sz.PayoutUploadSerializer)
        result = services.preview_import(name, content)
        result["rows"] = [{**r, "amount": r["amount"].amount} for r in result["rows"]]
        return Response(sz.PayoutImportPreviewSerializer(result).data)


class ImportCommitView(UploadIdempotency, GenericAPIView):
    permission_classes = [WRITE]
    parser_classes = [MultiPartParser, FormParser]
    pagination_class = None
    serializer_class = sz.PayoutBatchDetailSerializer

    @extend_schema(
        operation_id="payouts_import_commit",
        summary="Create a draft batch from a CSV/XLSX upload; any row error rejects it all",
        request={"multipart/form-data": sz.PayoutImportSerializer},
        parameters=[KEY],
        responses={
            201: sz.PayoutBatchDetailSerializer,
            400: problem("PAYOUT_FILE_INVALID, PAYOUT_FILE_HEADER_INVALID, VALIDATION_ERROR"),
            413: problem("PAYOUT_FILE_TOO_LARGE"),
            415: problem("PAYOUT_FILE_UNSUPPORTED"),
            422: problem("PAYOUT_IMPORT_INVALID (errors: [{row, field, message}])"),
            **COMMON,
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        v, name, content = _upload(request, sz.PayoutImportSerializer)
        batch = services.import_batch(request.actor, v["name"], name, content, v["note"])
        return Response(_batch_detail(batch), status=status.HTTP_201_CREATED)


class BatchAction(IdempotentMixin, GenericAPIView):
    """POST /payouts/batches/{id}/<action>. Subclasses set `body` and implement `run`."""

    permission_classes = [WRITE]
    pagination_class = None
    serializer_class = sz.PayoutBatchDetailSerializer
    body = None

    def run(self, actor, batch_id, data):
        raise NotImplementedError

    def handle_idempotent(self, request):
        data = {}
        if self.body is not None:
            s = self.body(data=request.data)
            s.is_valid(raise_exception=True)
            data = s.validated_data
        batch = self.run(request.actor, self.kwargs["batch_id"], data)
        return Response(_batch_detail(batch))


def _doc(op: str, summary: str, body=None, extra=None):
    return extend_schema(
        operation_id=op,
        summary=summary,
        request=body,
        parameters=[KEY],
        responses={
            200: sz.PayoutBatchDetailSerializer,
            400: problem("VALIDATION_ERROR, REASON_REQUIRED, IDEMPOTENCY_KEY_REQUIRED"),
            **NOT_FOUND,
            **CONFLICT,
            **COMMON,
            **(extra or {}),
        },
    )


class SubmitView(BatchAction):
    @_doc("payouts_batch_submit", "Submit a draft batch for approval")
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def run(self, actor, batch_id, data):
        return services.submit_batch(actor, batch_id)


class ApproveView(BatchAction):
    @_doc("payouts_batch_approve", "Approve a submitted batch (not by its creator or submitter)")
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def run(self, actor, batch_id, data):
        return services.approve_batch(actor, batch_id)


class CancelView(BatchAction):
    body = sz.PayoutReasonSerializer

    @_doc(
        "payouts_batch_cancel",
        "Cancel a batch before payment (holds stay with the requests)",
        sz.PayoutReasonSerializer,
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def run(self, actor, batch_id, data):
        return services.cancel_batch(actor, batch_id, data["reason"])


class ProcessView(BatchAction):
    body = sz.PayoutProcessSerializer

    @_doc(
        "payouts_batch_process",
        "Start processing an approved batch through a provider (manual, or a gateway stub)",
        sz.PayoutProcessSerializer,
        {
            503: problem("PAYOUT_PROVIDER_NOT_CONFIGURED"),
            501: problem("PAYOUT_PROVIDER_NOT_IMPLEMENTED"),
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def run(self, actor, batch_id, data):
        return services.process_batch(actor, batch_id, data["provider"])


class BatchMarkPaidView(BatchAction):
    body = sz.PayoutBatchPaidSerializer

    @_doc(
        "payouts_batch_mark_paid",
        "Mark every pending item paid under one bank reference",
        sz.PayoutBatchPaidSerializer,
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def run(self, actor, batch_id, data):
        return services.mark_batch_paid(actor, batch_id, data["txn_ref"])


class ExportView(Staff):
    permission_classes = [WRITE]
    serializer_class = sz.PayoutExportQuerySerializer

    @extend_schema(
        operation_id="payouts_batch_export",
        summary="Download an approved batch as CSV (default) or XLSX (`?fmt=xlsx`) for the portal",
        parameters=[sz.PayoutExportQuerySerializer],
        responses={
            200: {"text/csv": {"type": "string"}, XLSX: {"type": "string", "format": "binary"}},
            400: problem("INVALID_FILTER"),
            **NOT_FOUND,
            **CONFLICT,
            **COMMON,
        },
    )
    def get(self, request, batch_id):
        p = parse_query(request, sz.PayoutExportQuerySerializer)
        name, content, ctype = services.export_batch(request.actor, batch_id, p.get("fmt", "csv"))
        response = HttpResponse(content, content_type=ctype)
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        response["Cache-Control"] = "private, no-store"
        return response


class ResultsPreviewView(Staff):
    permission_classes = [WRITE]
    parser_classes = [MultiPartParser, FormParser]
    serializer_class = sz.PayoutReconcileSerializer

    @extend_schema(
        operation_id="payouts_results_preview",
        summary="Dry run of a paid-results file against a batch: what would be paid or failed",
        request={"multipart/form-data": sz.PayoutUploadSerializer},
        responses={
            200: sz.PayoutReconcileSerializer,
            400: problem("PAYOUT_FILE_INVALID, PAYOUT_FILE_HEADER_INVALID"),
            **NOT_FOUND,
            **CONFLICT,
            **COMMON,
        },
    )
    def post(self, request, batch_id):
        _, name, content = _upload(request, sz.PayoutUploadSerializer)
        result = services.reconcile_results(request.actor, batch_id, name, content, dry_run=True)
        return Response(sz.PayoutReconcileSerializer(result).data)


class ResultsCommitView(UploadIdempotency, GenericAPIView):
    permission_classes = [WRITE]
    parser_classes = [MultiPartParser, FormParser]
    pagination_class = None
    serializer_class = sz.PayoutReconcileSerializer

    @extend_schema(
        operation_id="payouts_results_commit",
        summary="Apply a paid-results file: marks items paid or failed (all rows valid or nothing)",
        request={"multipart/form-data": sz.PayoutUploadSerializer},
        parameters=[KEY],
        responses={
            200: sz.PayoutReconcileSerializer,
            400: problem("PAYOUT_FILE_INVALID, PAYOUT_FILE_HEADER_INVALID"),
            422: problem("PAYOUT_RESULTS_INVALID (errors: [{row, field, message}])"),
            **NOT_FOUND,
            **CONFLICT,
            **COMMON,
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        _, name, content = _upload(request, sz.PayoutUploadSerializer)
        result = services.reconcile_results(
            request.actor, self.kwargs["batch_id"], name, content, dry_run=False
        )
        return Response(sz.PayoutReconcileSerializer(result).data)


def _item_response(item) -> Response:
    return Response({**sz.PayoutItemSerializer(item).data, "withdrawal_id": item.withdrawal_id})


class ItemMarkPaidView(IdempotentMixin, GenericAPIView):
    permission_classes = [WRITE]
    pagination_class = None
    serializer_class = sz.PayoutItemSerializer

    @extend_schema(
        operation_id="payouts_item_mark_paid",
        summary="Mark one item paid with the bank/MFS transaction reference (idempotent)",
        request=sz.PayoutPaidSerializer,
        parameters=[KEY],
        responses={
            200: sz.PayoutItemSerializer,
            400: problem("VALIDATION_ERROR"),
            **NOT_FOUND,
            **CONFLICT,
            **COMMON,
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        s = sz.PayoutPaidSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        item = services.mark_item_paid(
            request.actor, self.kwargs["item_id"], v["txn_ref"], v.get("paid_at")
        )
        return _item_response(item)


class ItemMarkFailedView(IdempotentMixin, GenericAPIView):
    permission_classes = [WRITE]
    pagination_class = None
    serializer_class = sz.PayoutItemSerializer

    @extend_schema(
        operation_id="payouts_item_mark_failed",
        summary="Mark one item failed with a reason (a withdrawal's hold is released)",
        request=sz.PayoutReasonSerializer,
        parameters=[KEY],
        responses={
            200: sz.PayoutItemSerializer,
            400: problem("REASON_REQUIRED"),
            **NOT_FOUND,
            **CONFLICT,
            **COMMON,
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        s = sz.PayoutReasonSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        item = services.mark_item_failed(
            request.actor, self.kwargs["item_id"], s.validated_data["reason"]
        )
        return _item_response(item)


# ---------------------------------------------------------------- withdrawals


def _wd_or_404(actor, withdrawal_id):
    wd = selectors.get_withdrawal(actor, withdrawal_id)
    if wd is None:
        raise ApiError("WITHDRAWAL_NOT_FOUND", 404, "Withdrawal request not found.")
    return wd


def _wd_detail(wd) -> dict:
    data = dict(sz.WithdrawalSerializer(wd).data)
    data["history"] = [
        {**sz.PayoutHistorySerializer(h).data, "item_id": h.item_id}
        for h in selectors.withdrawal_history(wd)
    ]
    return data


class WithdrawalsView(IdempotentMixin, GenericAPIView):
    permission_classes = [RolePermission.for_roles("customer", *selectors.STAFF_ROLES)]
    serializer_class = sz.WithdrawalSerializer

    @extend_schema(
        operation_id="withdrawals_list",
        summary="Your withdrawal requests, newest first",
        parameters=[sz.WithdrawalOwnQuerySerializer],
        responses={
            200: sz.WithdrawalSerializer(many=True),
            400: problem("INVALID_FILTER"),
            **COMMON,
        },
    )
    def get(self, request):
        p = parse_query(request, sz.WithdrawalOwnQuerySerializer)
        rows = self.paginate_queryset(
            selectors.list_own_withdrawals(request.actor.user_id, p.get("status"))
        )
        return self.get_paginated_response(sz.WithdrawalSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="withdrawals_create",
        summary="Request a wallet withdrawal; the amount is held at once (idempotent)",
        request=sz.WithdrawalCreateSerializer,
        parameters=[KEY],
        responses={
            201: sz.WithdrawalSerializer,
            400: problem("VALIDATION_ERROR, INVALID_AMOUNT, IDEMPOTENCY_KEY_REQUIRED"),
            409: problem("INSUFFICIENT_WALLET_BALANCE, WITHDRAWAL_LIMIT_REACHED"),
            **COMMON,
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        s = sz.WithdrawalCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        wd = services.request_withdrawal(
            request.actor, Money.of(v["amount"]), v["method"], v["account_name"], v["account_ref"]
        )
        return Response(sz.WithdrawalSerializer(wd).data, status=status.HTTP_201_CREATED)


class WithdrawalDetailView(Staff):
    permission_classes = [CUSTOMER_OR_STAFF]
    serializer_class = sz.WithdrawalDetailSerializer

    @extend_schema(
        operation_id="withdrawals_read",
        summary="One withdrawal request with its status history",
        responses={200: sz.WithdrawalDetailSerializer, **NOT_FOUND, **COMMON},
    )
    def get(self, request, withdrawal_id):
        return Response(_wd_detail(_wd_or_404(request.actor, withdrawal_id)))


class WithdrawalCancelView(IdempotentMixin, GenericAPIView):
    permission_classes = [CUSTOMER_OR_STAFF]
    pagination_class = None
    serializer_class = sz.WithdrawalSerializer

    @extend_schema(
        operation_id="withdrawals_cancel",
        summary="Cancel your own request while it is still waiting (the hold is released)",
        parameters=[KEY],
        request=None,
        responses={200: sz.WithdrawalSerializer, **NOT_FOUND, **CONFLICT, **COMMON},
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        wd = services.cancel_own_withdrawal(request.actor, self.kwargs["withdrawal_id"])
        return Response(sz.WithdrawalSerializer(wd).data)


class StaffWithdrawalsView(Staff):
    permission_classes = [READ]
    pagination_class = DefaultCursorPagination
    serializer_class = sz.WithdrawalSerializer

    @extend_schema(
        operation_id="payouts_withdrawals_list",
        summary="All customers' withdrawal requests (staff), filter by status or user",
        parameters=[sz.WithdrawalQuerySerializer],
        responses={
            200: sz.WithdrawalSerializer(many=True),
            400: problem("INVALID_FILTER"),
            **COMMON,
        },
    )
    def get(self, request):
        p = parse_query(request, sz.WithdrawalQuerySerializer)
        qs = selectors.list_withdrawals(request.actor, p.get("status"), p.get("user_id"))
        rows = self.paginate_queryset(qs)
        return self.get_paginated_response(sz.WithdrawalSerializer(rows, many=True).data)


class WithdrawalApproveView(IdempotentMixin, GenericAPIView):
    permission_classes = [WRITE]
    pagination_class = None
    serializer_class = sz.WithdrawalSerializer

    @extend_schema(
        operation_id="payouts_withdrawal_approve",
        summary="Put a request into a draft batch (a new one when batch_id is omitted)",
        request=sz.WithdrawalApproveSerializer,
        parameters=[KEY],
        responses={200: sz.WithdrawalSerializer, **NOT_FOUND, **CONFLICT, **COMMON},
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        s = sz.WithdrawalApproveSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        wd = services.approve_withdrawal(
            request.actor, self.kwargs["withdrawal_id"], v.get("batch_id"), v["batch_name"]
        )
        return Response(sz.WithdrawalSerializer(wd).data)


class WithdrawalRejectView(IdempotentMixin, GenericAPIView):
    permission_classes = [WRITE]
    pagination_class = None
    serializer_class = sz.WithdrawalSerializer

    @extend_schema(
        operation_id="payouts_withdrawal_reject",
        summary="Reject a request with a reason; the hold is released",
        request=sz.PayoutReasonSerializer,
        parameters=[KEY],
        responses={
            200: sz.WithdrawalSerializer,
            400: problem("REASON_REQUIRED"),
            **NOT_FOUND,
            **CONFLICT,
            **COMMON,
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        s = sz.PayoutReasonSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        wd = services.reject_withdrawal(
            request.actor, self.kwargs["withdrawal_id"], s.validated_data["reason"]
        )
        return Response(sz.WithdrawalSerializer(wd).data)


# ---------------------------------------------------------------- exchange rates


class RatesView(IdempotentMixin, GenericAPIView):
    """Public read of the rates in force (display only); finance/admin add a new rate."""

    pagination_class = None
    allow_anonymous = False

    def get_permissions(self):
        return [AllowAny()] if self.request.method == "GET" else [WRITE()]

    serializer_class = sz.FxRatesSerializer

    @extend_schema(
        operation_id="fx_rates_list",
        summary="Current exchange rates (BDT per 1 unit of currency); display only",
        parameters=[sz.FxRatesQuerySerializer],
        responses={200: sz.FxRatesSerializer, 400: problem("INVALID_FILTER")},
    )
    def get(self, request):
        p = parse_query(request, sz.FxRatesQuerySerializer)
        amount = p.get("amount")
        rows = []
        for r in selectors.current_rates():
            row = {
                "currency": r.currency,
                "rate": r.rate,
                "effective_from": r.effective_from,
                "source_note": r.source_note,
            }
            if amount is not None:
                found = selectors.convert(amount, r.currency)
                row["converted"] = {"amount": found["amount"], "currency": r.currency}
            rows.append(row)
        data = sz.FxRatesSerializer({"base": "BDT", "note": NOTE, "rates": rows}).data
        return Response(data)

    @extend_schema(
        operation_id="fx_rates_create",
        summary="Add a rate to the history (idempotent); never edits old rows",
        request=sz.FxRateCreateSerializer,
        parameters=[KEY],
        responses={
            201: sz.FxRateSerializer,
            400: problem("VALIDATION_ERROR, IDEMPOTENCY_KEY_REQUIRED"),
            409: problem("FX_RATE_EXISTS, FX_RATE_LARGE_CHANGE"),
            **COMMON,
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        s = sz.FxRateCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        row = services.set_exchange_rate(
            request.actor,
            v["currency"],
            v["rate"],
            v.get("effective_from"),
            v["source_note"],
            v["confirm_large_change"],
        )
        return Response(sz.FxRateSerializer(row).data, status=status.HTTP_201_CREATED)


class RateHistoryView(Staff):
    permission_classes = [READ]
    pagination_class = DefaultCursorPagination
    serializer_class = sz.FxRateSerializer

    @extend_schema(
        operation_id="fx_rates_history",
        summary="Every rate ever entered for one currency, newest first",
        parameters=[sz.FxRateHistoryQuerySerializer],
        responses={200: sz.FxRateSerializer(many=True), 400: problem("INVALID_FILTER"), **COMMON},
    )
    def get(self, request):
        p = parse_query(request, sz.FxRateHistoryQuerySerializer)
        rows = self.paginate_queryset(selectors.rate_history(p["currency"]))
        return self.get_paginated_response(sz.FxRateSerializer(rows, many=True).data)
