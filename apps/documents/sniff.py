"""File type detection by content (magic bytes), never by the client's extension or MIME type.

Allowlist: PDF, DOCX, XLSX, PNG, JPEG, and CSV. CSV has no magic number, so it is accepted only
when the bytes are plain UTF-8 text without NULs or other control characters, and the upload is
named `.csv` (the extension is only a tie-breaker for plain text, never a way into another type).
Nothing here executes or renders the file; ZIP containers are only listed, never extracted.
"""

import io
import zipfile
from dataclasses import dataclass

from apps.kernel.errors import ApiError

MAX_ZIP_ENTRIES = 5000
MAX_ZIP_UNCOMPRESSED = 100 * 1024 * 1024
TEXT_SNIFF_BYTES = 64 * 1024


@dataclass(frozen=True)
class Sniffed:
    kind: str  # pdf | docx | xlsx | png | jpeg | csv
    content_type: str
    extension: str


PDF = Sniffed("pdf", "application/pdf", "pdf")
DOCX = Sniffed(
    "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
)
XLSX = Sniffed("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx")
PNG = Sniffed("png", "image/png", "png")
JPEG = Sniffed("jpeg", "image/jpeg", "jpg")
CSV = Sniffed("csv", "text/csv", "csv")
ALLOWED_KINDS = ("pdf", "docx", "xlsx", "png", "jpeg", "csv")
IMAGE_KINDS = ("png", "jpeg")


def unsupported() -> ApiError:
    return ApiError(
        "DOCUMENT_TYPE_UNSUPPORTED",
        415,
        "Only PDF, DOCX, XLSX, CSV, PNG and JPEG files are accepted.",
    )


def invalid(detail: str) -> ApiError:
    return ApiError("DOCUMENT_FILE_INVALID", 400, detail)


def check_zip(archive: zipfile.ZipFile) -> list[str]:
    """Names of a ZIP container after zip-bomb, encryption and path checks (nothing extracted)."""
    infos = archive.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise invalid("The archive has too many entries.")
    if sum(i.file_size for i in infos) > MAX_ZIP_UNCOMPRESSED:
        raise invalid("The archive expands to too much data.")
    names = []
    for info in infos:
        if info.flag_bits & 0x1:
            raise invalid("Encrypted files are not accepted.")
        if info.filename.startswith(("/", "\\")) or ".." in info.filename.split("/"):
            raise invalid("The archive contains unsafe paths.")
        names.append(info.filename)
    return names


def _sniff_ooxml(data: bytes) -> Sniffed:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise unsupported() from None
    with archive:
        names = check_zip(archive)
        if any(n.lower().endswith("vbaproject.bin") for n in names):
            raise invalid("Files with macros are not accepted.")
        if "[Content_Types].xml" not in names:
            raise unsupported()
        if "word/document.xml" in names:
            return DOCX
        if "xl/workbook.xml" in names:
            return XLSX
    raise unsupported()


def _sniff_csv(data: bytes, declared_name: str) -> Sniffed:
    if not declared_name.lower().endswith(".csv"):
        raise unsupported()
    head = data[:TEXT_SNIFF_BYTES]
    if b"\x00" in head or head.lstrip().startswith((b"<", b"MZ", b"#!")):
        raise unsupported()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise unsupported() from None
    bad = sum(1 for ch in text[:TEXT_SNIFF_BYTES] if ord(ch) < 32 and ch not in "\t\r\n")
    if bad:
        raise unsupported()
    return CSV


def sniff(data: bytes, declared_name: str = "") -> Sniffed:
    """The detected type of `data`, or ApiError 415 (unsupported) / 400 (unsafe container)."""
    if data.startswith(b"%PDF-"):
        return PDF
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if data.startswith(b"\xff\xd8\xff"):
        return JPEG
    if data.startswith(b"PK\x03\x04"):
        return _sniff_ooxml(data)
    return _sniff_csv(data, declared_name)
