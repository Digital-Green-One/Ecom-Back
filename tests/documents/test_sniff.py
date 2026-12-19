import io
import zipfile

import pytest

from apps.documents import sniff
from apps.kernel.errors import ApiError
from tests.documents import files


@pytest.mark.parametrize(
    ("data", "name", "kind"),
    [
        (files.pdf(), "x.bin", "pdf"),  # the name is irrelevant for binary types
        (files.docx(), "x.txt", "docx"),
        (files.xlsx(), "x.pdf", "xlsx"),
        (files.png(), "photo.jpg", "png"),
        (files.jpeg(), "photo.png", "jpeg"),
        (files.csv_bytes(), "rows.csv", "csv"),
        ("name,city\nআমিনা,ঢাকা\n".encode(), "rows.CSV", "csv"),
    ],
)
def test_detects_by_content(data, name, kind):
    assert sniff.sniff(data, name).kind == kind


@pytest.mark.parametrize(
    ("data", "name"),
    [
        (b"MZ\x90\x00" + b"\x00" * 50, "setup.exe"),
        (b"#!/bin/sh\necho hi\n", "run.csv"),
        (b"<html><script>alert(1)</script></html>", "page.csv"),
        (b"a,b\n1,2\n", "notes.txt"),  # plain text is only CSV when named .csv
        (b"a,b\x00\n1,2\n", "rows.csv"),  # NUL byte
        (b"\xff\xfe\x00\x00", "rows.csv"),
        (b"PK\x03\x04not really a zip", "a.docx"),
        (files.ooxml({"other/file.xml": "<a/>"}), "a.docx"),  # a zip, but neither docx nor xlsx
    ],
)
def test_rejects_unknown_types(data, name):
    with pytest.raises(ApiError) as exc:
        sniff.sniff(data, name)
    assert exc.value.code == "DOCUMENT_TYPE_UNSUPPORTED" and exc.value.status == 415


def test_extension_cannot_smuggle_another_type_in():
    # A PDF named .csv is still a PDF; an executable named .pdf is rejected.
    assert sniff.sniff(files.pdf(), "a.csv").kind == "pdf"
    with pytest.raises(ApiError):
        sniff.sniff(b"MZ\x90\x00 binary", "a.pdf")


def test_macros_encrypted_and_traversal_are_rejected():
    with pytest.raises(ApiError) as exc:
        sniff.sniff(
            files.ooxml({"word/document.xml": "<a/>", "word/vbaProject.bin": "x"}), "a.docx"
        )
    assert exc.value.code == "DOCUMENT_FILE_INVALID"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("../evil.xml", "x")
        z.writestr("word/document.xml", "<a/>")
    with pytest.raises(ApiError) as exc:
        sniff.sniff(buf.getvalue(), "a.docx")
    assert exc.value.code == "DOCUMENT_FILE_INVALID"


def test_zip_bomb_is_rejected(monkeypatch):
    monkeypatch.setattr(sniff, "MAX_ZIP_UNCOMPRESSED", 100)
    with pytest.raises(ApiError) as exc:
        sniff.sniff(files.docx("x" * 500), "a.docx")
    assert exc.value.code == "DOCUMENT_FILE_INVALID"
