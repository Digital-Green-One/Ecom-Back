"""Text extraction and OCR. Pure functions over bytes: no database, no network.

The files are untrusted. Nothing is executed or rendered: PDFs are read with pypdf, DOCX/XLSX
containers are opened with `zipfile` after a zip-bomb check (DOCX XML is parsed with the standard
library after rejecting DTDs/entities), CSV with the csv module. OCR shells out to the tesseract
binary (no shell, bounded time, image re-encoded by Pillow first); it runs only when
DOCUMENT_OCR_ENABLED is true and the binary exists, otherwise the result is `ocr_unavailable`.
"""

import csv
import io
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

from django.conf import settings

from apps.documents import sniff

MAX_PDF_PAGES = 200
MAX_OCR_IMAGES = 20
MAX_IMAGE_PIXELS = 40_000_000
MAX_XML_BYTES = 30 * 1024 * 1024
MAX_SHEETS = 20
MAX_SHEET_ROWS = 20000
MAX_CSV_ROWS = 50000
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# Private-use characters mark search hits in snippets, so they must never be in indexed text.
MARK_START, MARK_END = "\ue000", "\ue001"
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ue000\ue001]")
_SPACES = re.compile(r"[ \t\u00a0]+")
_BLANKS = re.compile(r"\n{3,}")


class ExtractionError(Exception):
    """The file cannot be read. `permanent` errors (corrupt, encrypted) are never retried."""

    def __init__(self, detail: str, permanent: bool = True) -> None:
        super().__init__(detail)
        self.detail = detail
        self.permanent = permanent


@dataclass(frozen=True)
class Extraction:
    text: str
    pages: int | None = None
    ocr_unavailable: str = ""  # reason text could not be read without OCR; "" = nothing missing


def ocr_available() -> bool:
    return bool(settings.DOCUMENT_OCR_ENABLED and shutil.which(settings.DOCUMENT_OCR_BINARY))


def ocr_state() -> str:
    """`disabled` (DOCUMENT_OCR_ENABLED false), `missing_binary` or `ready`."""
    if not settings.DOCUMENT_OCR_ENABLED:
        return "disabled"
    return "ready" if shutil.which(settings.DOCUMENT_OCR_BINARY) else "missing_binary"


def clean(text: str) -> str:
    text = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANKS.sub("\n\n", text).strip()[: settings.DOCUMENT_MAX_TEXT_CHARS]


def ocr_image(data: bytes) -> str:
    """OCR one image (PNG/JPEG bytes). Raises ExtractionError; the caller checked availability."""
    from PIL import Image  # noqa: PLC0415 - only needed on the OCR path

    try:
        image = Image.open(io.BytesIO(data))
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise ExtractionError("The image is too large to OCR.")
        image = image.convert("L")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError("The image could not be decoded.") from None
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [
                shutil.which(settings.DOCUMENT_OCR_BINARY) or settings.DOCUMENT_OCR_BINARY,
                "stdin",
                "stdout",
                "-l",
                settings.DOCUMENT_OCR_LANGS,
            ],
            input=buffer.getvalue(),
            capture_output=True,
            timeout=settings.DOCUMENT_OCR_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ExtractionError("OCR timed out.", permanent=False) from None
    except OSError:
        raise ExtractionError("OCR could not be started.", permanent=False) from None
    if done.returncode != 0:
        raise ExtractionError("OCR failed.", permanent=False)
    return done.stdout.decode("utf-8", errors="replace")


def _ocr_unavailable_reason() -> str:
    state = ocr_state()
    if state == "disabled":
        return "OCR is disabled (DOCUMENT_OCR_ENABLED=false)."
    return "The OCR binary was not found on the server."


def from_image(data: bytes) -> Extraction:
    if not ocr_available():
        return Extraction("", pages=1, ocr_unavailable=_ocr_unavailable_reason())
    return Extraction(clean(ocr_image(data)), pages=1)


def from_pdf(data: bytes) -> Extraction:
    from pypdf import PdfReader  # noqa: PLC0415

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise ExtractionError("The PDF is password protected.")
        pages = list(reader.pages)[:MAX_PDF_PAGES]
        chunks = [(page.extract_text() or "") for page in pages]
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError("The PDF could not be read.") from None
    text = clean("\n\n".join(chunks))
    total = len(reader.pages)
    if text:
        return Extraction(text, pages=total)
    # No text layer: a scan. OCR the embedded page images when possible.
    if not ocr_available():
        return Extraction("", pages=total, ocr_unavailable=_ocr_unavailable_reason())
    ocr_chunks: list[str] = []
    seen = 0
    try:
        for page in pages:
            for image in page.images:
                if seen >= MAX_OCR_IMAGES:
                    break
                seen += 1
                ocr_chunks.append(ocr_image(image.data))
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError("The scanned pages could not be read.") from None
    if not seen:
        return Extraction("", pages=total, ocr_unavailable="No text or images found in the PDF.")
    return Extraction(clean("\n\n".join(ocr_chunks)), pages=total)


def _open_zip(data: bytes) -> zipfile.ZipFile:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        sniff.check_zip(archive)
    except zipfile.BadZipFile:
        raise ExtractionError("The file is not a valid Office document.") from None
    except Exception as exc:
        if isinstance(exc, ExtractionError):
            raise
        raise ExtractionError("The file is not a valid Office document.") from None
    return archive


def _read_member(archive: zipfile.ZipFile, name: str) -> bytes:
    info = archive.getinfo(name)
    if info.file_size > MAX_XML_BYTES:
        raise ExtractionError("The document part is too large.")
    return archive.read(name)


def _paragraph_text(p: ET.Element) -> str:
    parts: list[str] = []
    for node in p.iter():
        if node.tag == f"{W}t" and node.text:
            parts.append(node.text)
        elif node.tag == f"{W}tab":
            parts.append("\t")
        elif node.tag in (f"{W}br", f"{W}cr"):
            parts.append("\n")
    return "".join(parts)


def from_docx(data: bytes) -> Extraction:
    with _open_zip(data) as archive:
        try:
            xml = _read_member(archive, "word/document.xml")
        except KeyError:
            raise ExtractionError("The document body is missing.") from None
    if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
        raise ExtractionError("The document contains forbidden XML declarations.")
    try:
        root = ET.fromstring(xml)  # noqa: S314 - DTDs/entities rejected above, size capped
    except ET.ParseError:
        raise ExtractionError("The document XML is malformed.") from None
    lines = [_paragraph_text(p) for p in root.iter(f"{W}p")]
    return Extraction(clean("\n".join(lines)))


def from_xlsx(data: bytes) -> Extraction:
    from openpyxl import load_workbook  # noqa: PLC0415

    with _open_zip(data):
        pass
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ExtractionError("The spreadsheet could not be read.") from None
    lines: list[str] = []
    budget = settings.DOCUMENT_MAX_TEXT_CHARS
    sheets = list(workbook.worksheets[:MAX_SHEETS])
    try:
        for sheet in sheets:
            lines.append(f"[{sheet.title}]")
            for index, row in enumerate(sheet.iter_rows(values_only=True)):
                if index >= MAX_SHEET_ROWS or budget <= 0:
                    break
                line = "\t".join("" if v is None else str(v) for v in row).rstrip("\t")
                if line:
                    lines.append(line)
                    budget -= len(line)
    except Exception:
        raise ExtractionError("The spreadsheet could not be read.") from None
    finally:
        workbook.close()
    return Extraction(clean("\n".join(lines)), pages=len(sheets))


def from_csv(data: bytes) -> Extraction:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ExtractionError("The CSV is not valid UTF-8.") from None
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    lines: list[str] = []
    try:
        for index, row in enumerate(csv.reader(io.StringIO(text), dialect)):
            if index >= MAX_CSV_ROWS:
                break
            lines.append("\t".join(row))
    except csv.Error:
        raise ExtractionError("The CSV could not be parsed.") from None
    return Extraction(clean("\n".join(lines)))


EXTRACTORS = {
    "pdf": from_pdf,
    "docx": from_docx,
    "xlsx": from_xlsx,
    "csv": from_csv,
    "png": from_image,
    "jpeg": from_image,
}


def kind_of(content_type: str) -> str:
    for candidate in (sniff.PDF, sniff.DOCX, sniff.XLSX, sniff.PNG, sniff.JPEG, sniff.CSV):
        if candidate.content_type == content_type:
            return candidate.kind
    raise ExtractionError("Unsupported file type.")


def extract(content_type: str, data: bytes) -> Extraction:
    return EXTRACTORS[kind_of(content_type)](data)
