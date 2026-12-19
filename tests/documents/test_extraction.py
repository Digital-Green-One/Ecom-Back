import subprocess

import pytest

from apps.documents import extraction, sniff
from tests.documents import files


def test_pdf_docx_xlsx_csv_text():
    assert "INV-2041" in extraction.extract(sniff.PDF.content_type, files.pdf()).text
    assert extraction.extract(sniff.DOCX.content_type, files.docx("Line one\nLine two")).text == (
        "Line one\nLine two"
    )
    sheet = extraction.extract(sniff.XLSX.content_type, files.xlsx()).text
    assert "[Stock]" in sheet and "SHIRT-RED-M 12" in sheet
    csv_text = extraction.extract(sniff.CSV.content_type, files.csv_bytes()).text
    assert "Acme Fabrics 5400" in csv_text


def test_highlight_marks_and_controls_never_reach_the_index():
    dirty = f"a{extraction.MARK_START}b\x00c{extraction.MARK_END}"
    assert extraction.clean(dirty) == "abc"


def test_text_is_capped(settings):
    settings.DOCUMENT_MAX_TEXT_CHARS = 50
    assert len(extraction.clean("word " * 100)) <= 50


def test_docx_with_entities_is_refused():
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaa">]>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>&a;</w:t></w:r></w:p></w:body></w:document>"
    )
    with pytest.raises(extraction.ExtractionError):
        extraction.from_docx(files.ooxml({"word/document.xml": bomb}))


def test_corrupt_pdf_is_a_permanent_error():
    with pytest.raises(extraction.ExtractionError) as exc:
        extraction.from_pdf(b"%PDF-1.4 definitely not a pdf")
    assert exc.value.permanent


def test_scanned_input_without_ocr_is_ocr_unavailable(settings):
    settings.DOCUMENT_OCR_ENABLED = False
    out = extraction.from_image(files.png())
    assert out.text == "" and "disabled" in out.ocr_unavailable
    assert extraction.from_pdf(files.blank_pdf()).ocr_unavailable  # no text layer
    settings.DOCUMENT_OCR_ENABLED = True
    settings.DOCUMENT_OCR_BINARY = "definitely-not-installed-ocr"
    assert extraction.ocr_state() == "missing_binary"
    assert "not found" in extraction.from_image(files.png()).ocr_unavailable


def test_ocr_runs_the_binary_without_a_shell(settings, monkeypatch):
    settings.DOCUMENT_OCR_ENABLED = True
    seen = {}
    monkeypatch.setattr(extraction.shutil, "which", lambda name: f"/usr/bin/{name}")

    def fake_run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return subprocess.CompletedProcess(argv, 0, stdout=b"Total  due\n  5400 \n", stderr=b"")

    monkeypatch.setattr(extraction.subprocess, "run", fake_run)
    out = extraction.from_image(files.png())
    assert out.text == "Total due\n5400"
    assert seen["argv"][1:4] == ["stdin", "stdout", "-l"] and not seen["kwargs"].get("shell")
    assert seen["kwargs"]["timeout"] == settings.DOCUMENT_OCR_TIMEOUT_SECONDS
    # a scanned PDF is OCR'd through its embedded images
    assert extraction.from_pdf(files.scanned_pdf()).text == "Total due\n5400"


def test_ocr_failure_modes(settings, monkeypatch):
    settings.DOCUMENT_OCR_ENABLED = True
    monkeypatch.setattr(extraction.shutil, "which", lambda name: f"/usr/bin/{name}")

    def boom(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(extraction.subprocess, "run", boom)
    with pytest.raises(extraction.ExtractionError) as exc:
        extraction.from_image(files.png())
    assert not exc.value.permanent
    with pytest.raises(extraction.ExtractionError):
        extraction.ocr_image(b"not an image")
