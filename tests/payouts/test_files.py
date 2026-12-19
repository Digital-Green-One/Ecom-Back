import io

import pytest
from openpyxl import Workbook, load_workbook

from apps.payouts import files
from tests.payouts.conftest import approved_batch, processing_batch

pytestmark = pytest.mark.django_db

HEADER = "payee_name,method,account_ref,amount,purpose,reference\n"
GOOD = (
    HEADER
    + "Acme,bank,1234567890,1500.00,vendor,INV-1\nRahim,bKash,01712345678,500.5,employee,May\n"
)


def xlsx_bytes(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_preview_csv_shows_rows_and_all_errors_without_saving(maker):
    text = HEADER + (
        "Acme,bank,1234567890,1500.00,vendor,INV-1\n"
        "Bad,bkash,123,10,vendor,\n"
        "Neg,bank,1234567890,-5,vendor,\n"
        "Frac,nagad,01812345678,10.123,refund,\n"
        "Wd,bank,1234567890,10,customer_withdrawal,\n"
        "Acme,bank,1234567890,1500.00,vendor,INV-1\n"
    )
    r = maker.upload("/payouts/batches/import/preview", "p.csv", text.encode())
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and body["valid_rows"] == 1 and body["total_rows"] == 6
    got = {(e["row"], e["field"]) for e in body["errors"]}
    assert got == {
        (3, "account_ref"),
        (4, "amount"),
        (5, "amount"),
        (6, "purpose"),
        (7, "row"),
    }
    assert maker.get("/payouts/batches").json()["results"] == []


def test_commit_csv_creates_draft_and_errors_create_nothing(maker):
    r = maker.upload("/payouts/batches/import", "b.csv", GOOD.encode(), name="May run")
    assert r.status_code == 201, r.content
    b = r.json()
    assert (b["source"], b["status"], b["total_amount"]) == ("csv", "draft", "2000.50")
    assert b["items"][1]["method"] == "bkash" and b["items"][1]["account_ref"] == "01712345678"

    bad = GOOD + "X,bank,1,5,vendor,\n"
    r = maker.upload("/payouts/batches/import", "b.csv", bad.encode(), name="bad")
    assert r.status_code == 422 and r.json()["code"] == "PAYOUT_IMPORT_INVALID"
    assert r.json()["errors"][0]["row"] == 4
    assert len(maker.get("/payouts/batches").json()["results"]) == 1


def test_commit_replays_with_same_idempotency_key(maker):
    a = maker.upload("/payouts/batches/import", "b.csv", GOOD.encode(), key="up1", name="n")
    b = maker.upload("/payouts/batches/import", "b.csv", GOOD.encode(), key="up1", name="n")
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"]
    assert len(maker.get("/payouts/batches").json()["results"]) == 1


def test_replay_survives_a_new_multipart_boundary(maker):
    """Browsers pick a fresh boundary on every request; the key must still replay."""
    from rest_framework.test import APIClient

    def send(boundary):
        client: APIClient = maker.client
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="b.csv"\r\n'
            f"Content-Type: text/csv\r\n\r\n{GOOD}\r\n--{boundary}\r\n"
            f'Content-Disposition: form-data; name="name"\r\n\r\nn\r\n--{boundary}--\r\n'
        )
        return client.post(
            "/api/v1/payouts/batches/import",
            data=body.encode(),
            content_type=f"multipart/form-data; boundary={boundary}",
            HTTP_IDEMPOTENCY_KEY="bound1",
        )

    a, b = send("AAAA1111"), send("BBBB2222")
    assert a.status_code == b.status_code == 201, (a.content, b.content)
    assert a.json()["id"] == b.json()["id"]


def test_xlsx_import(maker):
    data = xlsx_bytes(
        [
            ["Payee Name", "Method", "Account Ref", "Amount", "Purpose", "Reference"],
            ["Acme", "bank", "1234567890", 1500, "vendor", "INV"],
            ["Rahim", "nagad", "01812345678", 99.5, "refund", None],
        ]
    )
    r = maker.upload("/payouts/batches/import", "b.xlsx", data, name="x")
    assert r.status_code == 201, r.content
    assert r.json()["source"] == "xlsx" and r.json()["total_amount"] == "1599.50"


@pytest.mark.parametrize(
    "name,content,code,status",
    [
        ("a.csv", "payee_name,amount\nA,1\n", "PAYOUT_FILE_HEADER_INVALID", 400),
        (
            "a.csv",
            HEADER.strip() + ",extra\nA,bank,1234567890,1,vendor,,x\n",
            "PAYOUT_FILE_HEADER_INVALID",
            400,
        ),
        ("a.txt", "x", "PAYOUT_FILE_UNSUPPORTED", 415),
        ("a.csv", "", "VALIDATION_ERROR", 400),
        ("a.xlsx", "not a zip", "PAYOUT_FILE_INVALID", 400),
        ("a.csv", HEADER + "A,bank,1234567890,1,vendor,\n" * 1001, "PAYOUT_FILE_TOO_LARGE", 413),
    ],
)
def test_bad_files_are_rejected(maker, name, content, code, status):
    r = maker.upload("/payouts/batches/import/preview", name, content.encode())
    assert (r.status_code, r.json()["code"]) == (status, code)


def test_oversize_upload_rejected(maker):
    big = (HEADER + "A,cash,,1,vendor," + "x" * (files.MAX_UPLOAD_BYTES)).encode()
    r = maker.upload("/payouts/batches/import/preview", "a.csv", big)
    assert r.status_code in (400, 413)


def test_only_finance_may_upload(customer):
    assert (
        customer.upload("/payouts/batches/import/preview", "a.csv", GOOD.encode()).status_code
        == 403
    )


def test_export_csv_and_xlsx_and_formula_injection(maker, checker):
    evil = {
        "payee_name": '=HYPERLINK("http://x")',
        "method": "cash",
        "account_ref": "",
        "amount": "10.00",
        "purpose": "vendor",
        "reference": "@cmd",
    }
    b = approved_batch(maker, checker, [evil])
    assert maker.get(f"/payouts/batches/{b['id']}/export").status_code == 200
    csv_r = maker.get(f"/payouts/batches/{b['id']}/export", fmt="csv")
    text = csv_r.content.decode("utf-8-sig")
    assert text.splitlines()[0] == ",".join(files.EXPORT_COLUMNS)
    assert "'=HYPERLINK" in text and "'@cmd" in text
    assert "attachment" in csv_r["Content-Disposition"]
    xl = maker.get(f"/payouts/batches/{b['id']}/export", fmt="xlsx")
    ws = load_workbook(io.BytesIO(xl.content)).active
    assert [c.value for c in ws[1]] == list(files.EXPORT_COLUMNS)
    assert ws[2][2].value.startswith("'=")


def test_export_needs_approval(maker):
    from tests.payouts.conftest import make_batch

    b = make_batch(maker)
    r = maker.get(f"/payouts/batches/{b['id']}/export")
    assert (r.status_code, r.json()["code"]) == (409, "PAYOUT_BATCH_INVALID_STATE")


def results_csv(items, status="paid", prefix="BANK"):
    lines = ["item_ref,status,txn_ref,failure_reason"]
    for n, it in enumerate(items):
        lines.append(f"{it['id']},{status},{prefix}-{n},")
    return "\n".join(lines).encode()


def test_reconcile_results_dry_run_then_commit_then_replay(maker, checker):
    b = processing_batch(maker, checker)
    items = b["items"]
    url = f"/payouts/batches/{b['id']}/results"
    content = (
        "item_ref,status,txn_ref,failure_reason\n"
        f"{items[0]['id']},paid,BANK-77,\n"
        f"{items[1]['id']},failed,,Wrong account\n"
    ).encode()

    prev = maker.upload(f"{url}/preview", "r.csv", content)
    assert prev.status_code == 200
    body = prev.json()
    assert (body["ok"], body["pay"], body["fail"], body["applied"]) == (True, 1, 1, False)
    assert maker.get(f"/payouts/batches/{b['id']}").json()["status"] == "processing"

    done = maker.upload(url, "r.csv", content)
    assert done.status_code == 200 and done.json()["applied"] is True
    detail = maker.get(f"/payouts/batches/{b['id']}").json()
    assert detail["status"] == "paid"
    assert [i["status"] for i in detail["items"]] == ["paid", "failed"]
    assert detail["items"][0]["txn_ref"] == "BANK-77"

    again = maker.upload(url, "r.csv", content)  # a fresh key: rows are simply unchanged
    assert again.status_code == 200 and again.json()["unchanged"] == 2


def test_reconcile_errors_apply_nothing(maker, checker):
    b = processing_batch(maker, checker)
    items = b["items"]
    content = (
        "item_ref,status,txn_ref,failure_reason,amount\n"
        f"{items[0]['id']},paid,B-1,,1500.00\n"
        f"{items[1]['id']},paid,B-2,,999.00\n"
        "3f1c2f6e-0000-4000-8000-000000000000,paid,B-3,,\n"
        f"{items[0]['id']},paid,B-1,,\n"
    ).encode()
    r = maker.upload(f"/payouts/batches/{b['id']}/results", "r.csv", content)
    assert (r.status_code, r.json()["code"]) == (422, "PAYOUT_RESULTS_INVALID")
    got = {(e["row"], e["field"]) for e in r.json()["errors"]}
    assert got == {(3, "amount"), (4, "item_ref"), (5, "item_ref")}
    detail = maker.get(f"/payouts/batches/{b['id']}").json()
    assert {i["status"] for i in detail["items"]} == {"pending"}


def test_reconcile_conflicting_reference_is_rejected(maker, checker):
    b = processing_batch(maker, checker)
    item = b["items"][0]
    maker.post(f"/payouts/items/{item['id']}/mark-paid", {"txn_ref": "FIRST"})
    content = f"item_ref,status,txn_ref,failure_reason\n{item['id']},paid,SECOND,\n".encode()
    r = maker.upload(f"/payouts/batches/{b['id']}/results", "r.csv", content)
    assert r.status_code == 422
