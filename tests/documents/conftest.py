import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.kernel.context import reset_context
from tests.catalog.conftest import client_for  # noqa: F401
from tests.documents import files

API = "/api/v1/documents"


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


@pytest.fixture(autouse=True)
def docs_on(settings, tmp_path):
    """Documents enabled, local storage under a throwaway MEDIA_ROOT, OCR off."""
    settings.DOCUMENT_ENABLED = True
    settings.DOCUMENT_STORAGE_BACKEND = "local"
    settings.MEDIA_ROOT = str(tmp_path / "media")
    settings.DOCUMENT_OCR_ENABLED = False


@pytest.fixture
def post_file(django_capture_on_commit_callbacks):
    """POST a file; the queued extraction task runs (eagerly) when the transaction commits."""

    def go(client, content=None, name="invoice.pdf", **fields):
        content = files.pdf() if content is None else content
        data = {"file": SimpleUploadedFile(name, content), **fields}
        with django_capture_on_commit_callbacks(execute=True):
            return client.post(API, data, format="multipart")

    return go
