"""Tiny valid sample files, built in memory (no fixtures on disk)."""

import io
import zipfile

from openpyxl import Workbook
from PIL import Image
from reportlab.pdfgen import canvas


def pdf(text: str = "Invoice INV-2041 from Acme Fabrics total 5400 BDT") -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, invariant=1)
    c.drawString(72, 720, text)
    c.save()
    return buf.getvalue()


def blank_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, invariant=1)
    c.showPage()
    c.save()
    return buf.getvalue()


def scanned_pdf() -> bytes:
    """A PDF whose only content is an embedded raster image (no text layer)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, invariant=1)
    image = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(image, format="PNG")
    image.seek(0)
    from reportlab.lib.utils import ImageReader

    c.drawImage(ImageReader(image), 72, 600, 100, 100)
    c.save()
    return buf.getvalue()


def docx(text: str = "Supply contract with Dhaka Trims clause seven") -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in text.split("\n"))
    document = (
        '<?xml version="1.0" encoding="UTF-8"?><w:document '
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    return ooxml({"word/document.xml": document})


def ooxml(parts: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        for name, content in parts.items():
            z.writestr(name, content)
    return buf.getvalue()


def xlsx(rows=(("sku", "qty"), ("SHIRT-RED-M", 12))) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Stock"
    for row in rows:
        ws.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def png(color="white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (30, 30), color).save(buf, format="PNG")
    return buf.getvalue()


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (30, 30), "red").save(buf, format="JPEG")
    return buf.getvalue()


def csv_bytes(text="supplier,amount\nAcme Fabrics,5400\n") -> bytes:
    return text.encode()
