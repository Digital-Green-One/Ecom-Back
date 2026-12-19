"""General ledger and balance sheet. Read-only; balances come from journal lines, nothing stored.
Header accounts aggregate their descendants; the running balance follows the account's normal side.
"""

import base64
import csv
import io
import uuid
from datetime import date
from decimal import Decimal

from django.db.models import Sum

from apps.accounting.models import Account, JournalLine
from apps.kernel.errors import ApiError

ZERO = Decimal("0.00")
PAGE = 25
MAX_PAGE = 100
SECTIONS = (("asset", "Assets"), ("liability", "Liabilities"), ("equity", "Equity"))


def _net(lines) -> Decimal:
    row = lines.aggregate(d=Sum("debit"), c=Sum("credit"))
    return (row["d"] or ZERO) - (row["c"] or ZERO)


def resolve_account(ref: str) -> Account:
    acct = None
    try:
        acct = Account.objects.filter(pk=uuid.UUID(ref)).first()
    except ValueError:
        pass
    acct = acct or Account.objects.filter(code=ref).first()
    if acct is None:
        raise ApiError("ACCOUNT_NOT_FOUND", 404, "Account not found.")
    return acct


def _descendant_ids(acct: Account) -> list:
    kids: dict = {}
    for pid, cid in Account.objects.exclude(parent=None).values_list("parent_id", "id"):
        kids.setdefault(pid, []).append(cid)
    out, stack = [acct.pk], [acct.pk]
    while stack:
        for cid in kids.get(stack.pop(), []):
            out.append(cid)
            stack.append(cid)
    return out


def _sign(acct: Account) -> int:
    return 1 if acct.normal_side == "debit" else -1


def _cursor_offset(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        n = int(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, UnicodeError):
        n = -1
    if n < 0:
        raise ApiError("INVALID_FILTER", 400, "Invalid cursor.")
    return n


def _encode(n: int) -> str:
    return base64.urlsafe_b64encode(str(n).encode()).decode()


def general_ledger(
    acct: Account,
    start: date | None,
    end: date | None,
    cursor: str | None = None,
    page_size: int | None = PAGE,
) -> dict:
    """`page_size=None` returns every line (CSV export)."""
    sign = _sign(acct)
    ids = _descendant_ids(acct)
    base = JournalLine.objects.filter(account_id__in=ids)
    opening = sign * _net(base.filter(entry__entry_date__lt=start)) if start else ZERO
    inrange = base
    if start:
        inrange = inrange.filter(entry__entry_date__gte=start)
    if end:
        inrange = inrange.filter(entry__entry_date__lte=end)
    inrange = inrange.select_related("entry", "account").order_by(
        "entry__entry_date", "entry__created_at", "created_at", "id"
    )
    totals = inrange.aggregate(d=Sum("debit"), c=Sum("credit"))
    total_d, total_c = totals["d"] or ZERO, totals["c"] or ZERO
    closing = opening + sign * (total_d - total_c)
    offset = _cursor_offset(cursor) if page_size else 0
    running = opening
    if offset:
        before = inrange[:offset]
        running += sign * sum((ln.debit - ln.credit for ln in before), ZERO)
    page = list(inrange[offset : offset + page_size + 1] if page_size else inrange)
    nxt = None
    if page_size and len(page) > page_size:
        page = page[:page_size]
        nxt = _encode(offset + page_size)
    results = []
    for ln in page:
        running += sign * (ln.debit - ln.credit)
        results.append(
            {
                "date": ln.entry.entry_date,
                "entry_id": ln.entry_id,
                "memo": ln.entry.memo,
                "account_code": ln.account.code,
                "debit": ln.debit,
                "credit": ln.credit,
                "balance": running,
            }
        )
    return {
        "account": acct,
        "start": start,
        "end": end,
        "opening_balance": opening,
        "closing_balance": closing,
        "total_debit": total_d,
        "total_credit": total_c,
        "next": nxt,
        "results": results,
    }


def _safe(v) -> str:
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "@") or (s[:1] == "-" and not _is_num(s)) else s


def _is_num(s: str) -> bool:
    try:
        Decimal(s)
        return True
    except ArithmeticError:
        return False


def _csv(rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    for r in rows:
        w.writerow([_safe(c) for c in r])
    return buf.getvalue()


def general_ledger_csv(data: dict) -> str:
    rows = [["date", "entry_id", "memo", "account", "debit", "credit", "balance"]]
    rows.append(["", "", "Opening balance", "", "", "", data["opening_balance"]])
    for r in data["results"]:
        rows.append(
            [r["date"], r["entry_id"], r["memo"], r["account_code"], r["debit"], r["credit"]]
            + [r["balance"]]
        )
    rows.append(["", "", "Closing balance", "", data["total_debit"], data["total_credit"]])
    rows[-1].append(data["closing_balance"])
    return _csv(rows)


def balance_sheet(as_of: date) -> dict:
    accounts = list(Account.objects.all())
    own: dict = {}
    for aid, d, c in (
        JournalLine.objects.filter(entry__entry_date__lte=as_of)
        .values("account_id")
        .annotate(d=Sum("debit"), c=Sum("credit"))
        .values_list("account_id", "d", "c")
    ):
        own[aid] = (d or ZERO) - (c or ZERO)
    kids: dict = {}
    for a in accounts:
        kids.setdefault(a.parent_id, []).append(a)
    rolled: dict = {}

    def roll(a: Account) -> Decimal:
        rolled[a.pk] = own.get(a.pk, ZERO) + sum((roll(k) for k in kids.get(a.pk, [])), ZERO)
        return rolled[a.pk]

    for root in kids.get(None, []):
        roll(root)
    by_type = {t: ZERO for t in ("asset", "liability", "equity", "revenue", "expense")}
    for root in kids.get(None, []):
        by_type[root.type] += rolled[root.pk]

    def walk(a: Account, depth: int, sign: int, out: list) -> None:
        amount = sign * rolled[a.pk]
        if amount:
            out.append(
                {
                    "account_id": a.pk,
                    "code": a.code,
                    "name": a.name,
                    "depth": depth,
                    "is_header": not a.is_postable,
                    "amount": amount,
                }
            )
        for k in kids.get(a.pk, []):
            walk(k, depth + 1, sign, out)

    sections = []
    for type_, label in SECTIONS:
        sign = 1 if type_ == "asset" else -1
        rows: list = []
        for root in kids.get(None, []):
            if root.type == type_:
                walk(root, 0, sign, rows)
        sections.append(
            {"key": type_, "label": label, "rows": rows, "total": sign * by_type[type_]}
        )
    earnings = -(by_type["revenue"] + by_type["expense"])
    assets, liabilities, equity = (s["total"] for s in sections)
    return {
        "as_of": as_of,
        "sections": sections,
        "current_earnings": earnings,
        "total_assets": assets,
        "total_liabilities_and_equity": liabilities + equity + earnings,
        "balanced": assets == liabilities + equity + earnings,
    }


def balance_sheet_csv(data: dict) -> str:
    rows = [["section", "code", "name", "amount"]]
    for s in data["sections"]:
        for r in s["rows"]:
            rows.append([s["label"], r["code"], "  " * r["depth"] + r["name"], r["amount"]])
        rows.append([s["label"], "", f"Total {s['label'].lower()}", s["total"]])
    rows.append(["Equity", "", "Current period earnings", data["current_earnings"]])
    rows.append(["", "", "Total assets", data["total_assets"]])
    rows.append(["", "", "Total liabilities and equity", data["total_liabilities_and_equity"]])
    rows.append(["", "", "Balanced", "yes" if data["balanced"] else "no"])
    return _csv(rows)
