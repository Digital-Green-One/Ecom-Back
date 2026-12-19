"""SSLCommerz. The IPN/return payload is never trusted: success is decided by re-querying the
validation API with `val_id` (the caller checks tran_id/amount/currency against the attempt)."""

from urllib.parse import parse_qsl

from django.conf import settings

from apps.payments.gateways.base import (
    GatewayFailed,
    GatewayNotConfigured,
    Outcome,
    RefundRequest,
    RefundResult,
    Session,
    SessionRequest,
    to_decimal,
)
from apps.payments.gateways.http import HttpClient, HttpError


class SslcommerzGateway:
    name = "sslcommerz"

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def _creds(self) -> tuple[str, str]:
        store, password = settings.SSLCOMMERZ_STORE_ID, settings.SSLCOMMERZ_STORE_PASSWORD
        if not store or not password:
            raise GatewayNotConfigured(self.name)
        return store, password

    def create_session(self, request: SessionRequest) -> Session:
        store, password = self._creds()
        data = {
            "store_id": store,
            "store_passwd": password,
            "total_amount": str(request.amount),
            "currency": request.currency,
            "tran_id": request.reference,
            "success_url": request.success_url,
            "fail_url": request.fail_url,
            "cancel_url": request.cancel_url,
            "ipn_url": request.ipn_url,
            "cus_name": request.customer_name,
            "cus_email": request.email or "noreply@example.com",
            "cus_phone": request.phone,
            "cus_add1": request.address or "N/A",
            "cus_city": "Dhaka",
            "cus_country": "Bangladesh",
            "shipping_method": "NO",
            "product_name": request.description or f"Order {request.order_number}",
            "product_category": "general",
            "product_profile": "general",
        }
        try:
            body = self.http.post_form(
                f"{settings.SSLCOMMERZ_BASE_URL}/gwprocess/v4/api.php", data, {}
            )
        except HttpError as exc:
            raise GatewayFailed(self.name, str(exc)) from None
        if body.get("status") != "SUCCESS" or not body.get("GatewayPageURL"):
            raise GatewayFailed(self.name, str(body.get("failedreason", "no session")))
        return Session(str(body.get("sessionkey", "")), body["GatewayPageURL"])

    def parse_webhook(self, headers, body: bytes) -> Outcome | None:
        fields = dict(parse_qsl(body.decode(errors="replace"), keep_blank_values=True))
        return self.outcome_from_fields(fields)

    def outcome_from_fields(self, fields: dict) -> Outcome | None:
        tran_id, status, val_id = (
            fields.get("tran_id", ""),
            fields.get("status", ""),
            fields.get("val_id", ""),
        )
        if not tran_id:
            return None
        if status in ("VALID", "VALIDATED") and val_id:
            return self._validate(val_id, tran_id)
        mapped = {"FAILED": "failed", "CANCELLED": "cancelled", "EXPIRED": "expired"}.get(status)
        if mapped is None:
            return None
        return Outcome(f"{tran_id}:{status}", f"ipn.{status.lower()}", tran_id, mapped)

    def _validate(self, val_id: str, tran_id: str) -> Outcome:
        store, password = self._creds()
        try:
            data = self.http.get_json(
                f"{settings.SSLCOMMERZ_BASE_URL}/validator/api/validationserverAPI.php",
                {"val_id": val_id, "store_id": store, "store_passwd": password, "format": "json"},
                {},
            )
        except HttpError as exc:
            raise GatewayFailed(self.name, str(exc)) from None
        valid = data.get("status") in ("VALID", "VALIDATED")
        return Outcome(
            event_id=f"val:{val_id}",
            kind="ipn.validated",
            reference=str(data.get("tran_id", "")) if valid else tran_id,
            status="succeeded" if valid else "failed",
            amount=to_decimal(data.get("currency_amount") or data.get("amount")) if valid else None,
            currency=str(data.get("currency_type") or data.get("currency") or ""),
            txn_id=str(data.get("bank_tran_id", "")),
        )

    def refund(self, request: RefundRequest) -> RefundResult:
        store, password = self._creds()
        try:
            data = self.http.get_json(
                f"{settings.SSLCOMMERZ_BASE_URL}/validator/api/merchantTransIDvalidationAPI.php",
                {
                    "bank_tran_id": request.txn_id,
                    "refund_amount": str(request.amount),
                    "refund_remarks": request.reason[:200],
                    "refe_id": request.key[:30],
                    "store_id": store,
                    "store_passwd": password,
                    "v": "1",
                    "format": "json",
                },
                {},
            )
        except HttpError as exc:
            raise GatewayFailed(self.name, str(exc)) from None
        if data.get("status") not in ("success", "processing"):
            raise GatewayFailed(self.name, str(data.get("errorReason", "refund rejected")))
        return RefundResult(str(data.get("refund_ref_id", "")), data)
