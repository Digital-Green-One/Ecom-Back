"""Invoice PDF for one order, rendered from the order's own snapshot (prices, VAT, address, totals
as they were at checkout): later catalog, promotion or settings edits never change an invoice,
except the seller block, which is the shop's current details.

Uses reportlab's built-in Helvetica, which only covers Latin-1: other characters (e.g. Bangla
product names) print as `?`. The data stays complete in the order API.
"""

from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.ordering.models import Order

INK = colors.HexColor("#1f2937")
MUTED = colors.HexColor("#6b7280")
RULE = colors.HexColor("#d1d5db")
ACCENT = colors.HexColor("#111827")
METHODS = {"cod": "Cash on delivery", "online": "Online payment", "cash": "Cash", "card": "Card"}


def _text(value) -> str:
    """Escaped for reportlab markup and reduced to what the built-in font can print."""
    return escape(str(value or "").encode("latin-1", "replace").decode("latin-1"))


def _money(order: Order, value) -> str:
    return f"{order.currency} {Decimal(value):,.2f}"


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()["Normal"]

    def make(name, **kw):
        return ParagraphStyle(name, parent=base, **{"textColor": INK, **kw})

    return {
        "body": make("body", fontSize=9, leading=12),
        "muted": make("muted", fontSize=8.5, leading=11, textColor=MUTED),
        "right": make("right", fontSize=9, leading=12, alignment=2),
        "title": make("title", fontName="Helvetica-Bold", fontSize=20, leading=24),
        "label": make("label", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=MUTED),
        "head": make("head", fontName="Helvetica-Bold", fontSize=8.5, leading=11),
    }


def _address(order: Order) -> str:
    parts = [order.ship_line1, order.ship_line2, order.ship_city, order.ship_district]
    line = ", ".join(_text(p) for p in parts if p)
    return f"{line} {_text(order.ship_postal_code)}".strip()


def _totals(order: Order) -> list[tuple[str, str, bool]]:
    rows = [("Subtotal", _money(order, order.subtotal), False)]
    if order.discount_total > 0:
        label = f"Discount ({_text(order.coupon_code)})" if order.coupon_code else "Discount"
        rows.append((label, "-" + _money(order, order.discount_total), False))
    rows.append(("Delivery", _money(order, order.delivery_fee), False))
    rows.append(("Total", _money(order, order.grand_total), True))
    rows.append((f"VAT included ({_money(order, order.vat_total)})", "", False))
    if order.wallet_amount > 0:
        rows.append(("Paid from wallet", _money(order, order.wallet_amount), False))
    due = (
        Decimal("0") if order.payment_status == "paid" else order.grand_total - order.wallet_amount
    )
    rows.append(("Amount due", _money(order, due), True))
    return rows


def render_invoice(order: Order) -> bytes:
    """The invoice as PDF bytes. `order` must have its `lines` loaded (prefetched or not)."""
    st = _styles()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Invoice {order.number}",
        author=settings.ORDERING_INVOICE_SELLER_NAME,
    )
    placed = timezone.localtime(order.placed_at).strftime("%d %b %Y, %H:%M")
    method = METHODS.get(order.payment_method, order.payment_method)
    story: list = []

    seller = [Paragraph(_text(settings.ORDERING_INVOICE_SELLER_NAME), st["head"])]
    if settings.ORDERING_INVOICE_SELLER_ADDRESS:
        seller.append(Paragraph(_text(settings.ORDERING_INVOICE_SELLER_ADDRESS), st["muted"]))
    head = Table(
        [[Paragraph("INVOICE", st["title"]), seller]],
        colWidths=[90 * mm, 84 * mm],
        style=[("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (1, 0), (1, 0), "RIGHT")],
    )
    story += [head, Spacer(1, 6 * mm)]

    def block(label, *lines):
        return [Paragraph(label, st["label"])] + [Paragraph(x, st["body"]) for x in lines if x]

    meta = Table(
        [
            [
                block(
                    "BILLED TO",
                    f"<b>{_text(order.customer_name)}</b>",
                    _text(order.phone),
                    _text(order.email),
                    _address(order),
                ),
                block(
                    "INVOICE",
                    f"<b>{_text(order.number)}</b>",
                    f"Date: {placed}",
                    f"Status: {_text(order.status.capitalize())}",
                    f"Payment: {_text(method)} ({_text(order.payment_status)})",
                ),
            ]
        ],
        colWidths=[90 * mm, 84 * mm],
        style=[("VALIGN", (0, 0), (-1, -1), "TOP")],
    )
    story += [meta, Spacer(1, 7 * mm)]

    rows = [[Paragraph(h, st["head"]) for h in ("Item", "Qty", "Unit price", "Discount", "Total")]]
    for line in order.lines.all():
        variant = ", ".join(p for p in (line.color, line.size) if p)
        name = f"<b>{_text(line.product_name)}</b>"
        detail = " / ".join(p for p in (_text(line.sku), _text(variant)) if p)
        rows.append(
            [
                [Paragraph(name, st["body"]), Paragraph(detail, st["muted"])],
                Paragraph(str(line.qty), st["right"]),
                Paragraph(_money(order, line.unit_price), st["right"]),
                Paragraph(_money(order, line.discount) if line.discount else "-", st["right"]),
                Paragraph(_money(order, line.line_total), st["right"]),
            ]
        )
    items = Table(rows, colWidths=[78 * mm, 14 * mm, 28 * mm, 26 * mm, 28 * mm], repeatRows=1)
    items.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACCENT),
                ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story += [items, Spacer(1, 5 * mm)]

    totals = [
        [
            Paragraph(f"<b>{label}</b>" if bold else label, st["body"]),
            Paragraph(f"<b>{amount}</b>" if bold else amount, st["right"]),
        ]
        for label, amount, bold in _totals(order)
    ]
    box = Table(totals, colWidths=[56 * mm, 34 * mm], hAlign="RIGHT")
    box.setStyle(
        TableStyle([("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)])
    )
    story.append(box)
    if order.note:
        story += [
            Spacer(1, 5 * mm),
            Paragraph("NOTE", st["label"]),
            Paragraph(_text(order.note), st["body"]),
        ]
    story += [Spacer(1, 10 * mm), Paragraph("Thank you for your order.", st["muted"])]

    doc.build(story)
    return buffer.getvalue()
