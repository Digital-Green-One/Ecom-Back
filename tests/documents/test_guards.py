"""Guards for the documents module's safety promises."""

import ast
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests.catalog.conftest import client_for

APP = Path(__file__).resolve().parents[2] / "apps" / "documents"
pytestmark = pytest.mark.django_db


def test_feature_is_off_unless_the_environment_enables_it():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DOCUMENT_", "AWS_"))}
    env["DJANGO_SECRET_KEY"] = "x"
    code = (
        "import config.settings.base as b; "
        "print(b.DOCUMENT_ENABLED, b.DOCUMENT_OCR_ENABLED, b.DOCUMENT_STORAGE_BACKEND)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=APP.parents[1], env=env, capture_output=True, text=True
    )
    assert out.stdout.split() == ["False", "False", "local"], out.stderr
    # A bucket name switches the default to S3; an explicit backend still wins.
    env["AWS_STORAGE_BUCKET_NAME"] = "shop"
    for extra, expected in (({}, "s3"), ({"DOCUMENT_STORAGE_BACKEND": "local"}, "local")):
        out = subprocess.run(
            [sys.executable, "-c", code],
            cwd=APP.parents[1],
            env={**env, **extra},
            capture_output=True,
            text=True,
        )
        assert out.stdout.split() == ["False", "False", expected], out.stderr


def test_no_dangerous_calls_in_the_module():
    """Uploads are untrusted: nothing may execute, unpickle or shell out beyond the OCR binary."""
    banned = {"eval", "exec", "compile", "__import__"}
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in banned, f"{path.name}: {node.func.id}()"
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                assert not any(n.split(".")[0] in {"pickle", "marshal", "shelve"} for n in names)
            if isinstance(node, ast.keyword) and node.arg == "shell":
                raise AssertionError(f"{path.name}: shell= is forbidden")


def test_subprocess_is_confined_to_the_ocr_call():
    users = [
        p.name
        for p in APP.rglob("*.py")
        if "subprocess" in p.read_text() and "tests" not in p.parts
    ]
    assert users == ["extraction.py"]


def test_every_documents_endpoint_requires_a_signed_in_staff_member():
    paths = ["", "/status", "/search?q=a", f"/{uuid.uuid4()}", f"/{uuid.uuid4()}/download"]
    anon, customer = client_for(None), client_for("customer")
    for suffix in paths:
        url = f"/api/v1/documents{suffix}"
        assert anon.get(url).status_code == 401, url
        assert customer.get(url).status_code == 403, url
    for url in (f"/api/v1/documents/{uuid.uuid4()}/reprocess", "/api/v1/documents"):
        assert anon.post(url).status_code == 401
        assert customer.post(url).status_code == 403
