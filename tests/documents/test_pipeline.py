from datetime import timedelta

import pytest
from django.utils import timezone

from apps.documents import extraction, services, storage, tasks
from apps.documents.models import Document, Status
from tests.catalog.conftest import client_for
from tests.documents import files
from tests.documents.conftest import API

pytestmark = pytest.mark.django_db


def make(post_file, content=None, name="a.pdf", client=None):
    r = post_file(client or client_for("admin"), content, name=name)
    assert r.status_code == 201, r.content
    return Document.objects.get(pk=r.json()["id"])


def test_corrupt_file_fails_at_once_with_a_reason(post_file):
    doc = make(post_file, b"%PDF-1.4 truncated garbage")
    doc.refresh_from_db()
    assert doc.status == Status.FAILED and "could not be read" in doc.status_detail
    assert doc.attempts == 1  # a permanent error is not retried


def test_transient_failures_are_retried_a_bounded_number_of_times(post_file, monkeypatch, settings):
    settings.DOCUMENT_EXTRACT_MAX_ATTEMPTS = 3
    calls = []

    def flaky(content_type, data):
        calls.append(1)
        raise extraction.ExtractionError("OCR timed out.", permanent=False)

    monkeypatch.setattr(extraction, "extract", flaky)
    doc = make(post_file)
    doc.refresh_from_db()
    assert len(calls) == 3 and doc.attempts == 3 and doc.status == Status.FAILED
    assert doc.status_detail == "OCR timed out."


def test_a_retry_can_succeed(post_file, monkeypatch):
    real, seen = extraction.extract, []

    def once(content_type, data):
        seen.append(1)
        if len(seen) == 1:
            raise extraction.ExtractionError("transient", permanent=False)
        return real(content_type, data)

    monkeypatch.setattr(extraction, "extract", once)
    doc = make(post_file)
    doc.refresh_from_db()
    assert doc.status == Status.DONE and doc.attempts == 2 and "INV-2041" in doc.extracted_text


def test_unexpected_extractor_bug_never_crashes_or_sticks(post_file, monkeypatch):
    monkeypatch.setattr(extraction, "extract", lambda *a: 1 / 0)
    doc = make(post_file)
    doc.refresh_from_db()
    assert doc.status == Status.FAILED and doc.status_detail == "unexpected extraction error"


def test_storage_outage_during_extraction_is_retried_then_fails(post_file, monkeypatch):
    doc = make(post_file)
    backend = storage.get_storage("local")
    backend.delete(doc.storage_ref)
    Document.objects.filter(pk=doc.pk).update(status=Status.PENDING, attempts=0)
    tasks.extract.delay(str(doc.pk))
    doc.refresh_from_db()
    assert doc.status == Status.FAILED and doc.status_detail.startswith("storage:")


def test_ocr_unavailable_is_a_status_not_a_crash(post_file, settings, monkeypatch):
    doc = make(post_file, files.png(), "scan.png")
    assert doc.status == Status.OCR_UNAVAILABLE and "disabled" in doc.status_detail
    settings.DOCUMENT_OCR_ENABLED = True
    settings.DOCUMENT_OCR_BINARY = "no-such-binary"
    doc = make(post_file, files.png("black"), "scan2.png")
    assert doc.status == Status.OCR_UNAVAILABLE and "not found" in doc.status_detail
    assert doc.extracted_text == ""


def test_ocr_text_becomes_searchable(post_file, settings, monkeypatch):
    settings.DOCUMENT_OCR_ENABLED = True
    monkeypatch.setattr(extraction, "ocr_available", lambda: True)
    monkeypatch.setattr(extraction, "ocr_image", lambda data: "Handwritten receipt Rahman Textiles")
    admin = client_for("admin")
    doc = make(post_file, files.png(), "receipt.png", admin)
    assert doc.status == Status.DONE
    hits = admin.get(f"{API}/search", {"q": "rahman"}).json()["results"]
    assert [h["document"]["id"] for h in hits] == [str(doc.pk)]


def test_reprocess_resets_attempts_and_reruns(post_file, django_capture_on_commit_callbacks):
    admin = client_for("admin")
    doc = make(post_file, b"%PDF-1.4 garbage", client=admin)
    doc.refresh_from_db()
    assert doc.status == Status.FAILED
    with django_capture_on_commit_callbacks(execute=True):
        r = admin.post(f"{API}/{doc.pk}/reprocess")
    assert r.status_code == 202
    doc.refresh_from_db()
    assert doc.status == Status.FAILED and doc.attempts == 1  # re-ran from zero


def test_requeue_stuck_recovers_lost_jobs(post_file, settings):
    settings.DOCUMENT_EXTRACT_MAX_ATTEMPTS = 3
    admin = client_for("admin")
    lost = make(post_file, files.pdf("lost"), client=admin)
    stuck = make(post_file, files.pdf("stuck"), client=admin)
    spent = make(post_file, files.pdf("spent"), client=admin)
    old = timezone.now() - timedelta(hours=1)
    Document.objects.filter(pk=lost.pk).update(status=Status.PENDING, updated_at=old, text_chars=0)
    Document.objects.filter(pk=stuck.pk).update(
        status=Status.PROCESSING, attempts=1, updated_at=old
    )
    Document.objects.filter(pk=spent.pk).update(
        status=Status.PROCESSING, attempts=3, updated_at=old
    )
    assert services.requeue_stuck() == 2
    for doc in (lost, stuck):
        doc.refresh_from_db()
        assert doc.status == Status.DONE
    spent.refresh_from_db()
    assert spent.status == Status.FAILED and "never finished" in spent.status_detail


def test_extraction_of_a_deleted_document_is_skipped(post_file):
    admin = client_for("admin")
    doc = make(post_file, client=admin)
    assert admin.delete(f"{API}/{doc.pk}").status_code == 204
    Document.objects.filter(pk=doc.pk).update(status=Status.PENDING)
    assert services.run_extraction(doc.pk) == "skipped"


def test_storage_failure_on_upload_is_502_and_leaves_nothing_behind(post_file, monkeypatch):
    class Broken:
        code = "local"

        def put(self, key, data):
            raise storage.StorageError("disk full")

    monkeypatch.setitem(storage.BACKENDS, "local", Broken)
    r = post_file(client_for("admin"))
    assert (r.status_code, r.json()["code"]) == (502, "DOCUMENT_STORAGE_ERROR")
    assert not Document.objects.exists()


def test_unconfigured_google_drive_is_503_and_stores_nothing(post_file, settings):
    settings.DOCUMENT_STORAGE_BACKEND = "google_drive"
    r = post_file(client_for("admin"))
    assert (r.status_code, r.json()["code"]) == (503, "DOCUMENT_STORAGE_NOT_CONFIGURED")
    assert not Document.objects.exists()
    status = client_for("admin").get(f"{API}/status").json()
    assert status["storage_backend"] == "google_drive" and status["storage_configured"] is False


def test_documents_use_a_fake_google_drive_backend_end_to_end(post_file, settings, monkeypatch):
    blobs = {}

    class FakeDrive:
        code = "google_drive"

        def put(self, key, data):
            blobs[key] = data
            return key

        def get(self, ref):
            return blobs[ref]

        def delete(self, ref):
            blobs.pop(ref, None)

    monkeypatch.setitem(storage.BACKENDS, "google_drive", FakeDrive)
    settings.DOCUMENT_STORAGE_BACKEND = "google_drive"
    admin = client_for("admin")
    doc = make(post_file, client=admin)
    assert doc.storage_backend == "google_drive" and doc.status == Status.DONE
    assert len(blobs) == 1
    # switching the default backend later does not orphan the document
    settings.DOCUMENT_STORAGE_BACKEND = "local"
    assert admin.get(f"{API}/{doc.pk}/download").content == files.pdf()


def test_a_soft_time_limit_is_a_retried_transient_failure(post_file, monkeypatch, settings):
    from celery.exceptions import SoftTimeLimitExceeded

    settings.DOCUMENT_EXTRACT_MAX_ATTEMPTS = 2

    def hang(content_type, data):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(extraction, "extract", hang)
    doc = make(post_file)
    doc.refresh_from_db()
    assert doc.status == Status.FAILED and doc.attempts == 2
    assert doc.status_detail == "extraction timed out"
