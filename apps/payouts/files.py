"""Spreadsheet in/out for payout batches: CSV and XLSX only, no network, no macros, no Drive.

Uploads are untrusted: size and row limits, a strict header (unknown or missing columns are
rejected), every cell parsed into a typed value, and every problem reported as a row-level error
so a dry run can show them all at once. XLSX is read with openpyxl in read-only mode after the
zip's declared sizes were checked (zip bombs). Exports neutralise spreadsheet formula injection.
"""

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.payouts.models import Method, Purpose

MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_ROWS = 1000
MAX_ITEM_AMOUNT = Decimal("10000000.00")
MAX_UNCOMPRESSED_BYTES = 20 * 1024 * 1024
MOBILE = re.compile(r"^(?:\+?88)?(01[3-9]\d{8})$")
BANK_ACCOUNT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 \-/]{3,63}$")

INSTRUCTION_REQUIRED = ("payee_name", "method", "account_ref", "amount", "purpose")
INSTRUCTION_OPTIONAL = ("reference",)
EXPORT_COLUMNS = (
    "item_ref",
    "line_no",
    "payee_name",
    "method",
    "account_ref",
    "amount",
    "purpose",
    "reference",
)
RESULT_REQUIRED = ("item_ref", "status")
RESULT_OPTIONAL = ("txn_ref", "failure_reason", *EXPORT_COLUMNS[1:])
RESULT_STATUSES = ("paid", "failed")


@dataclass
class RowError:
    row: int
    field: str
    message: str


@dataclass
class ParsedInstructions:
    rows: list[dict] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)


def normalize_account_ref(method: str, value: str) -> str:
    """Canonical account reference, or ValueError. Mobile wallets: 01XXXXXXXXX."""
    value = value.strip()
    if method in (Method.BKASH, Method.NAGAD):
        match = MOBILE.match(value.replace(" ", "").replace("-", ""))
        if not match:
            raise ValueError("must be a Bangladeshi mobile number like 01712345678")
        return match.group(1)
    if method == Method.BANK:
        if not BANK_ACCOUNT.match(value):
            raise ValueError("must be a bank account number (4-64 letters, digits, - or /)")
        return value
    return value[:64]  # cash: optional note


def parse_amount(raw) -> Money:
    """A positive BDT amount with at most two decimals; ValueError otherwise."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ValueError("is required")
    if isinstance(raw, bool):
        raise ValueError("is not a number")
    try:
        text = str(raw).strip().replace(",", "")
        value = Decimal(repr(raw) if isinstance(raw, float) else text)
    except InvalidOperation:
        raise ValueError("is not a number") from None
    if not value.is_finite():
        raise ValueError("is not a number")
    if value != value.quantize(Decimal("0.01")):
        raise ValueError("has more than two decimal places")
    money = Money.of(value)
    if money.amount <= 0:
        raise ValueError("must be greater than zero")
    if money.amount > MAX_ITEM_AMOUNT:
        raise ValueError(f"must not exceed {MAX_ITEM_AMOUNT}")
    return money


def _invalid(message: str, status: int = 400, code: str = "PAYOUT_FILE_INVALID") -> ApiError:
    return ApiError(code, status, message)


def normalize_header(value) -> str:
    return re.sub(r"[\s\-]+", "_", str(value or "").strip().lower())


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def read_table(filename: str, data: bytes) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """(normalised header, [(sheet row number, cells)]) from a CSV or XLSX upload."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise _invalid("The file is larger than 2 MB.", 413, "PAYOUT_FILE_TOO_LARGE")
    if not data:
        raise _invalid("The file is empty.")
    name = (filename or "").lower()
    if name.endswith(".xlsx"):
        table = _read_xlsx(data)
    elif name.endswith(".csv"):
        table = _read_csv(data)
    else:
        raise _invalid("Only .csv and .xlsx files are accepted.", 415, "PAYOUT_FILE_UNSUPPORTED")
    if not table:
        raise _invalid("The file has no header row.")
    header = [normalize_header(c) for c in table[0][1]]
    rows = [(n, cells) for n, cells in table[1:] if any(c for c in cells)]
    if len(rows) > MAX_ROWS:
        raise _invalid(
            f"The file has more than {MAX_ROWS} data rows.", 413, "PAYOUT_FILE_TOO_LARGE"
        )
    return header, rows


def _read_csv(data: bytes) -> list[tuple[int, list[str]]]:
    if b"\x00" in data:
        raise _invalid("This does not look like a CSV file.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _invalid("The CSV must be UTF-8 encoded.") from None
    reader = csv.reader(io.StringIO(text))
    try:
        return [(n, [c.strip() for c in row]) for n, row in enumerate(reader, start=1)]
    except csv.Error as exc:
        raise _invalid(f"The CSV is malformed: {exc}") from None


def _read_xlsx(data: bytes) -> list[tuple[int, list[str]]]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > 200 or sum(i.file_size for i in infos) > MAX_UNCOMPRESSED_BYTES:
                raise _invalid("The spreadsheet is too large when unpacked.")
    except zipfile.BadZipFile:
        raise _invalid("This does not look like an .xlsx file.") from None
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise _invalid("The spreadsheet could not be read.") from None
    try:
        sheet = wb.worksheets[0]
        table = []
        for n, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            if n > MAX_ROWS + 50:
                raise _invalid(
                    f"The file has more than {MAX_ROWS} data rows.", 413, "PAYOUT_FILE_TOO_LARGE"
                )
            table.append((n, [_cell(c) for c in row]))
        # Trailing all-empty columns come from sheet dimensions; the header decides the width.
        return table
    finally:
        wb.close()


def check_header(header: list[str], required: tuple, optional: tuple) -> None:
    allowed = set(required) | set(optional)
    problems = []
    if missing := [c for c in required if c not in header]:
        problems.append("missing column(s): " + ", ".join(missing))
    named = [c for c in header if c]
    if unknown := sorted(set(named) - allowed):
        problems.append("unknown column(s): " + ", ".join(unknown))
    if dup := sorted({c for c in named if named.count(c) > 1}):
        problems.append("duplicate column(s): " + ", ".join(dup))
    if problems:
        raise ApiError(
            "PAYOUT_FILE_HEADER_INVALID",
            400,
            "Invalid header: " + "; ".join(problems) + ". Expected: " + ", ".join(required) + ".",
        )


def _row_dict(header: list[str], cells: list[str]) -> dict[str, str]:
    padded = [*cells, *[""] * (len(header) - len(cells))]
    return {h: padded[i] for i, h in enumerate(header) if h}


def parse_instructions(header: list[str], rows: list[tuple[int, list[str]]]) -> ParsedInstructions:
    check_header(header, INSTRUCTION_REQUIRED, INSTRUCTION_OPTIONAL)
    out = ParsedInstructions()
    seen: set[tuple] = set()
    for number, cells in rows:
        raw = _row_dict(header, cells)
        errors, item = validate_instruction(raw)
        out.errors += [RowError(number, f, m) for f, m in errors]
        if errors:
            continue
        key = (
            item["payee_name"].lower(),
            item["method"],
            item["account_ref"],
            item["amount"].amount,
            item["reference"],
        )
        if key in seen:
            out.errors.append(RowError(number, "row", "duplicates an earlier row in this file"))
            continue
        seen.add(key)
        out.rows.append({"row": number, **item})
    return out


def validate_instruction(raw: dict) -> tuple[list[tuple[str, str]], dict]:
    """([(field, message)], cleaned item) for one instruction row (file or JSON)."""
    errors: list[tuple[str, str]] = []
    item: dict = {}
    name = str(raw.get("payee_name", "")).strip()
    if not name or len(name) > 120:
        errors.append(("payee_name", "is required (at most 120 characters)"))
    item["payee_name"] = name
    method = str(raw.get("method", "")).strip().lower()
    if method not in Method.values:
        errors.append(("method", "must be one of " + ", ".join(Method.values)))
    item["method"] = method
    purpose = str(raw.get("purpose", "")).strip().lower().replace("-", "_")
    if purpose == Purpose.CUSTOMER_WITHDRAWAL:
        errors.append(
            ("purpose", "customer_withdrawal rows come from approved withdrawal requests only")
        )
    elif purpose not in Purpose.values:
        errors.append(("purpose", "must be one of vendor, employee, refund"))
    item["purpose"] = purpose
    ref = ""
    if method in Method.values:
        try:
            ref = normalize_account_ref(method, str(raw.get("account_ref", "")))
            if method != Method.CASH and not ref:
                raise ValueError("is required")
        except ValueError as exc:
            errors.append(("account_ref", str(exc)))
    item["account_ref"] = ref
    try:
        item["amount"] = parse_amount(raw.get("amount"))
    except ValueError as exc:
        errors.append(("amount", str(exc)))
    reference = str(raw.get("reference", "") or "").strip()
    if len(reference) > 120:
        errors.append(("reference", "must be at most 120 characters"))
    item["reference"] = reference
    return errors, item


def parse_results(header: list[str], rows: list[tuple[int, list[str]]]) -> ParsedInstructions:
    """Rows of a paid-results file: item_ref, status (paid|failed), txn_ref, failure_reason."""
    check_header(header, RESULT_REQUIRED, RESULT_OPTIONAL)
    out = ParsedInstructions()
    seen: set[str] = set()
    for number, cells in rows:
        raw = _row_dict(header, cells)
        item_ref = raw.get("item_ref", "").strip().lower()
        status = raw.get("status", "").strip().lower()
        txn = raw.get("txn_ref", "").strip()
        reason = raw.get("failure_reason", "").strip()
        bad = []
        if not item_ref:
            bad.append(("item_ref", "is required"))
        elif item_ref in seen:
            bad.append(("item_ref", "appears more than once in the file"))
        if status not in RESULT_STATUSES:
            bad.append(("status", "must be paid or failed"))
        if status == "paid" and not txn:
            bad.append(("txn_ref", "is required for paid rows"))
        if status == "failed" and not reason:
            bad.append(("failure_reason", "is required for failed rows"))
        if len(txn) > 120:
            bad.append(("txn_ref", "must be at most 120 characters"))
        amount = None
        if raw.get("amount", "").strip():
            try:
                amount = parse_amount(raw["amount"])
            except ValueError as exc:
                bad.append(("amount", str(exc)))
        if bad:
            out.errors += [RowError(number, f, m) for f, m in bad]
            continue
        seen.add(item_ref)
        out.rows.append(
            {
                "row": number,
                "item_ref": item_ref,
                "status": status,
                "txn_ref": txn,
                "failure_reason": reason[:255],
                "amount": amount,
            }
        )
    return out


def _safe(value) -> str:
    """Neutralise CSV/XLSX formula injection (=, @, and +/- that are not plain numbers)."""
    text = "" if value is None else str(value)
    if text[:1] in ("=", "@", "\t", "\r") or (
        text[:1] in ("+", "-") and not re.fullmatch(r"[+\-]?[\d\s\-]+(\.\d+)?", text)
    ):
        return "'" + text
    return text


def export_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(EXPORT_COLUMNS)
    for r in rows:
        writer.writerow([_safe(r[c]) for c in EXPORT_COLUMNS])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def export_xlsx(rows: list[dict]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Payouts")
    ws.append(list(EXPORT_COLUMNS))
    for r in rows:
        ws.append([_safe(r[c]) for c in EXPORT_COLUMNS])  # all text: keeps leading zeros
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
