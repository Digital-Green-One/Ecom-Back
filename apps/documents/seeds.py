# ruff: noqa: E501
"""Demo documents for local development (idempotent, dev only): a few small files (PDF, DOCX,
XLSX, CSV, a PNG scan) uploaded through the documents service into local storage
(`MEDIA_ROOT/documents`), text-extracted and indexed, so the document list, detail view, search
with highlights and the OCR indicator show real content. Rows are keyed by title. The feature
flag is switched on only while seeding; set `DOCUMENT_ENABLED=true` (the dev default) to browse
them."""

import io
import uuid
import zipfile
from datetime import timedelta
from xml.sax.saxutils import escape

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from apps.documents import services
from apps.documents.models import Document, Status
from apps.identity import contracts as identity
from apps.kernel.errors import ApiError
from apps.kernel.seeding import backdated, days_ago


def _pdf(title: str, lines: list[str]) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    page = canvas.Canvas(buffer, pagesize=A4)
    page.setTitle(title)
    page.setFont("Helvetica-Bold", 16)
    page.drawString(56, 790, title)
    page.setFont("Helvetica", 11)
    y = 760
    for line in lines:
        page.drawString(56, y, line)
        y -= 18
    page.save()
    return buffer.getvalue()


def _docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paragraphs)
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


def _xlsx(rows: list[list]) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _png(text: str) -> bytes:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (640, 220), "white")
    ImageDraw.Draw(image).text((20, 90), text, fill="black")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _csv(rows: list[str]) -> bytes:
    return ("\n".join(rows) + "\n").encode()


# (title, kind, file name, builder, tags, visibility, roles, store code, owner, age)
def _catalogue():
    return (
        (
            "Dhaka Textile Mills: price list Q4",
            "supplier_invoice",
            "dtm-price-list-q4.csv",
            _csv(
                [
                    "item,unit,price_bdt",
                    "Cotton poplin 60 inch,metre,310",
                    "Linen blend,metre,520",
                    "Georgette plain,metre,440",
                    "Silk dupion,metre,1180",
                ]
            ),
            "supplier,pricing,fabric",
            "roles",
            ["admin", "finance"],
            None,
            "finance",
            52,
        ),
        (
            "Supplier invoice DTM-2291",
            "supplier_invoice",
            "dtm-2291.pdf",
            _pdf(
                "Invoice DTM-2291",
                [
                    "Dhaka Textile Mills Ltd",
                    "Invoice date: demo",
                    "Cotton poplin 60 inch x 320 metres  BDT 99,200",
                    "Linen blend x 120 metres  BDT 62,400",
                    "Total payable: BDT 161,600",
                    "Payment terms: 30 days",
                ],
            ),
            "supplier,invoice,cotton",
            "staff",
            [],
            None,
            "finance",
            44,
        ),
        (
            "Tangail Weavers supply agreement",
            "contract",
            "tangail-agreement.docx",
            _docx(
                [
                    "Supply agreement between the shop and Tangail Weavers Cooperative.",
                    "1. The cooperative delivers handloom sarees monthly, minimum 40 pieces.",
                    "2. Payment is due 21 days after delivery. Late deliveries incur a 2 percent discount.",
                    "3. Either party may terminate with 60 days written notice.",
                ]
            ),
            "contract,handloom,supplier",
            "roles",
            ["admin", "manager", "finance"],
            None,
            "admin",
            38,
        ),
        (
            "Return and exchange policy (internal)",
            "policy",
            "returns-policy.pdf",
            _pdf(
                "Return and exchange policy",
                [
                    "Customers may return unworn items within 7 days of delivery.",
                    "Custom-fit pieces are exchanged only for a fit defect.",
                    "Refunds go to the original payment method or the wallet.",
                    "Support approves every return; warehouse inspects the item.",
                ],
            ),
            "policy,returns,support",
            "staff",
            [],
            None,
            "manager",
            30,
        ),
        (
            "Warehouse stock-taking checklist",
            "policy",
            "stock-taking.docx",
            _docx(
                [
                    "Weekly stock-taking checklist for the central warehouse.",
                    "Count every shelf bay, record discrepancies, and ask a manager to approve adjustments.",
                    "Keep damaged goods in the quarantine cage until reviewed.",
                ]
            ),
            "warehouse,checklist",
            "store",
            [],
            "CTR-WH",
            "warehouse",
            21,
        ),
        (
            "Staff salary sheet",
            "other",
            "salary-sheet.xlsx",
            _xlsx(
                [
                    ["Employee", "Position", "Monthly salary (BDT)"],
                    ["Shirin Akter", "Store manager", 55000],
                    ["Abdul Karim", "Accountant", 48000],
                    ["Salma Begum", "Tailor", 30000],
                ]
            ),
            "payroll,confidential",
            "private",
            [],
            None,
            "finance",
            15,
        ),
        (
            "Courier receipt (photo)",
            "other",
            "courier-receipt.png",
            _png("Steadfast receipt SF100012"),
            "courier,receipt,scan",
            "staff",
            [],
            None,
            "warehouse",
            7,
        ),
    )


def seed_documents(actors: dict[str, uuid.UUID], store_ids: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(("documents", "extracted", "ocr_pending"), 0)
    with override_settings(DOCUMENT_ENABLED=True, DOCUMENT_STORAGE_BACKEND="local"):
        for title, kind, filename, data, tags, visibility, roles, store, owner, age in _catalogue():
            if Document.objects.filter(title=title, deleted_at__isnull=True).exists():
                continue
            actor = identity.get_actor(actors["admin" if visibility == "store" else owner])
            when = min(days_ago(age), timezone.now() - timedelta(minutes=5))
            with backdated(when):
                try:
                    doc = services.upload(
                        actor,
                        SimpleUploadedFile(filename, data),
                        title,
                        kind,
                        tags.split(","),
                        visibility,
                        roles,
                        store_ids.get(store) if store else None,
                    )
                except ApiError as exc:
                    if exc.code == "DOCUMENT_DUPLICATE":
                        continue
                    raise
                if Document.objects.get(pk=doc.pk).status == Status.PENDING:
                    services.run_extraction(doc.pk)  # no worker in dev: run the pipeline inline
            made["documents"] += 1
            final = Document.objects.get(pk=doc.pk)
            made["extracted"] += final.status == Status.DONE
            made["ocr_pending"] += final.status == Status.OCR_UNAVAILABLE
    return made
