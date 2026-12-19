"""Tax codes and the VAT return. A tax code carries a percent rate, a kind (output for sales,
input for purchases) and optionally its own VAT account (default: the `vat_payable` /
`vat_receivable` system role). Journal lines are tagged on the TAXABLE line (net revenue, stock or
expense) with `tax_code` and `tax_amount`; the VAT itself has its own line on the VAT account.
Prices include VAT (as the catalog and checkout do), so input VAT is extracted from a gross amount.

Known limit: refunds post gross to sales returns; refund VAT is not reversed.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction

from apps.accounting import roles
from apps.accounting.chart import account_for_role
from apps.accounting.models import Account, JournalLine, TaxCode
from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
TAX_FIELDS = ("tax_code__code", "tax_code__name", "tax_code__kind", "tax_code__rate")


def vat_inclusive(gross: Decimal, rate: Decimal) -> Decimal:
    """VAT contained in a VAT-inclusive amount."""
    return (Decimal(gross) * Decimal(rate) / (Decimal(100) + Decimal(rate))).quantize(
        CENT, ROUND_HALF_UP
    )


def active_code(kind: str, on: date) -> TaxCode | None:
    qs = TaxCode.objects.filter(kind=kind, active=True).order_by("code")
    for code in qs:
        if (code.valid_from is None or code.valid_from <= on) and (
            code.valid_to is None or code.valid_to >= on
        ):
            return code
    return None


def get_by_code(code: str, kind: str, on: date) -> TaxCode:
    tc = TaxCode.objects.filter(code=code).first()
    if tc is None or not tc.active:
        raise ApiError("TAX_CODE_NOT_FOUND", 404, f"Tax code {code} not found or inactive.")
    if tc.kind != kind:
        raise ApiError("TAX_KIND_MISMATCH", 400, f"{code} is a {tc.kind} tax code.")
    if (tc.valid_from and on < tc.valid_from) or (tc.valid_to and on > tc.valid_to):
        raise ApiError("TAX_CODE_NOT_VALID", 400, f"{code} is not valid on {on}.")
    return tc


def vat_account(tc: TaxCode) -> Account:
    if tc.kind == "output":
        return tc.payable_account or account_for_role(roles.VAT_PAYABLE)
    return tc.receivable_account or account_for_role(roles.VAT_RECEIVABLE)


def _validate(rate, kind, valid_from, valid_to):
    if kind not in ("output", "input"):
        raise ApiError("VALIDATION_ERROR", 400, "Kind must be output or input.")
    if not Decimal(0) <= Decimal(rate) <= Decimal(100):
        raise ApiError("VALIDATION_ERROR", 400, "Rate must be between 0 and 100 percent.")
    if valid_from and valid_to and valid_to < valid_from:
        raise ApiError("VALIDATION_ERROR", 400, "valid_to is before valid_from.")


def _accounts(data: dict) -> None:
    for key, kind in (("payable_account_id", "liability"), ("receivable_account_id", "asset")):
        pk = data.get(key)
        if pk is not None:
            acct = Account.objects.filter(pk=pk, active=True, is_postable=True).first()
            if acct is None or acct.type != kind:
                raise ApiError(
                    "INVALID_TAX_ACCOUNT", 400, f"{key} must be an active postable {kind} account."
                )


def create_tax_code(actor: Actor, **data) -> TaxCode:
    _validate(data["rate"], data["kind"], data.get("valid_from"), data.get("valid_to"))
    _accounts(data)
    try:
        with transaction.atomic():
            tc = TaxCode.objects.create(**data)
            audit.record(
                "accounting.tax_code.created", "tax_code", str(tc.pk), after={"code": tc.code}
            )
    except IntegrityError:
        raise ApiError("TAX_CODE_EXISTS", 409, "Tax code already exists.") from None
    return tc


def update_tax_code(actor: Actor, tc: TaxCode, version: int, changes: dict) -> TaxCode:
    _validate(
        changes.get("rate", tc.rate),
        tc.kind,
        changes.get("valid_from", tc.valid_from),
        changes.get("valid_to", tc.valid_to),
    )
    _accounts(changes)
    before = {k: str(getattr(tc, k)) for k in changes}
    for k, v in changes.items():
        setattr(tc, k, v)
    with transaction.atomic():
        try:
            tc.save_with_version(version)
        except StaleVersion:
            raise
        audit.record(
            "accounting.tax_code.updated",
            "tax_code",
            str(tc.pk),
            before=before,
            after={k: str(v) for k, v in changes.items()},
        )
    return tc


def vat_return(start: date, end: date) -> dict:
    """Output VAT, input VAT and the net payable for entries dated in [start, end], per tax code."""
    rows: dict[str, dict] = {}
    lines = JournalLine.objects.filter(
        tax_code__isnull=False, entry__entry_date__gte=start, entry__entry_date__lte=end
    ).values(*TAX_FIELDS, "debit", "credit", "tax_amount")
    for ln in lines:
        out = ln["tax_code__kind"] == "output"
        sign = (ln["credit"] - ln["debit"]) if out else (ln["debit"] - ln["credit"])
        sign = Decimal(1) if sign > 0 else Decimal(-1)
        row = rows.setdefault(
            ln["tax_code__code"],
            {
                "code": ln["tax_code__code"],
                "name": ln["tax_code__name"],
                "kind": ln["tax_code__kind"],
                "rate": ln["tax_code__rate"],
                "taxable": ZERO,
                "vat": ZERO,
            },
        )
        row["taxable"] += (ln["credit"] - ln["debit"]) if out else (ln["debit"] - ln["credit"])
        row["vat"] += sign * (ln["tax_amount"] or ZERO)
    data = sorted(rows.values(), key=lambda r: r["code"])
    output = sum((r["vat"] for r in data if r["kind"] == "output"), ZERO)
    inp = sum((r["vat"] for r in data if r["kind"] == "input"), ZERO)
    return {
        "start": start,
        "end": end,
        "rows": data,
        "output_vat": output,
        "input_vat": inp,
        "net_payable": output - inp,
    }
