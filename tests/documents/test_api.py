import pytest

from apps.audit.models import AuditLog
from apps.documents.models import Document
from tests.catalog.conftest import client_for
from tests.documents import files
from tests.documents.conftest import API
from tests.inventory.conftest import make_store

pytestmark = pytest.mark.django_db


def upload_ok(post_file, client, content=None, **fields):
    r = post_file(client, content, **fields)
    assert r.status_code == 201, r.content
    return r.json()


def test_disabled_by_default_returns_503_except_status(settings):
    settings.DOCUMENT_ENABLED = False
    admin = client_for("admin")
    r = admin.get(API)
    assert (r.status_code, r.json()["code"]) == (503, "DOCUMENTS_DISABLED")
    assert admin.get(f"{API}/search?q=a").status_code == 503
    status = admin.get(f"{API}/status")
    assert status.status_code == 200 and status.json()["enabled"] is False
    assert client_for(None).get(API).status_code == 401  # auth is checked before the switch
    assert client_for("customer").get(API).status_code == 403


def test_status_reports_backend_and_ocr(settings):
    body = client_for("manager").get(f"{API}/status").json()
    assert body["enabled"] and body["storage_backend"] == "local" and body["storage_configured"]
    assert body["ocr_state"] == "disabled" and body["can_upload"] and body["can_manage"]
    assert "application/pdf" in body["allowed_types"]
    assert client_for("support").get(f"{API}/status").json()["can_upload"] is False


def test_upload_extracts_text_and_is_searchable(post_file):
    admin = client_for("admin")
    doc = upload_ok(
        post_file,
        admin,
        title="Acme invoice March",
        kind="supplier_invoice",
        tags=["acme", "March-24"],
    )
    assert doc["status"] == "pending"  # the response predates the worker
    detail = admin.get(f"{API}/{doc['id']}").json()
    assert detail["status"] == "done" and detail["tags"] == ["acme", "march-24"]
    assert "INV-2041" in detail["text_preview"] and detail["page_count"] == 1
    assert detail["content_type"] == "application/pdf" and detail["storage_backend"] == "local"
    hits = admin.get(f"{API}/search", {"q": "acme inv"}).json()["results"]
    assert [h["document"]["id"] for h in hits] == [doc["id"]]
    assert "\ue000" in hits[0]["snippet"]  # highlight markers around the match
    # title-only and tag-only matches work, and so does a still-being-typed last word
    assert admin.get(f"{API}/search", {"q": "March"}).json()["results"]
    assert admin.get(f"{API}/search", {"q": "fabr"}).json()["results"]
    assert admin.get(f"{API}/search", {"q": "nothing-like-this"}).json()["results"] == []


def test_title_is_searchable_before_extraction_finishes(client_for=client_for):
    admin = client_for("admin")
    r = admin.post(
        API,
        {
            "file": __import__("django.core.files.uploadedfile", fromlist=["x"]).SimpleUploadedFile(
                "a.pdf", files.pdf("hello")
            ),
            "title": "Zebra policy",
        },
        format="multipart",
    )
    assert r.status_code == 201  # on_commit never fired: still pending
    assert admin.get(f"{API}/search", {"q": "zebra"}).json()["results"]


def test_upload_validation(post_file, settings):
    admin = client_for("admin")
    assert post_file(admin, b"MZ\x90\x00 binary", "evil.pdf").status_code == 415
    assert post_file(admin, b"", "empty.pdf").status_code == 400
    settings.DOCUMENT_MAX_UPLOAD_BYTES = 100
    r = post_file(admin, files.pdf(), "big.pdf")
    assert (r.status_code, r.json()["code"]) == (413, "DOCUMENT_TOO_LARGE")
    settings.DOCUMENT_MAX_UPLOAD_BYTES = 10_000_000
    assert post_file(admin, files.pdf("a"), "a.pdf", tags=["bad tag!"]).status_code == 400
    assert post_file(admin, files.pdf("b"), "b.pdf", visibility="roles").status_code == 400
    assert post_file(admin, files.pdf("c"), "c.pdf", visibility="store").status_code == 400
    assert post_file(client_for("support"), files.pdf("d")).status_code == 403
    assert not Document.objects.exists()


def test_every_type_in_the_allowlist_uploads(post_file):
    admin = client_for("admin")
    samples = [
        (files.pdf("p"), "a.pdf"),
        (files.docx("d"), "a.docx"),
        (files.xlsx(), "a.xlsx"),
        (files.csv_bytes(), "a.csv"),
        (files.png(), "a.png"),
        (files.jpeg(), "a.jpg"),
    ]
    for content, name in samples:
        upload_ok(post_file, admin, content, name=name)
    statuses = dict(Document.objects.values_list("original_name", "status"))
    assert statuses["a.png"] == statuses["a.jpg"] == "ocr_unavailable"  # OCR is off
    assert {statuses[n] for n in ("a.pdf", "a.docx", "a.xlsx", "a.csv")} == {"done"}


def test_duplicate_is_rejected_and_only_revealed_when_visible(post_file):
    admin = client_for("admin")
    first = upload_ok(post_file, admin, visibility="private")
    again = post_file(admin, name="renamed.pdf")
    assert (again.status_code, again.json()["code"]) == (409, "DOCUMENT_DUPLICATE")
    assert again.json()["existing_id"] == first["id"]
    other = post_file(client_for("manager"))  # the admin's private doc is invisible to them
    assert other.status_code == 409 and "existing_id" not in other.json()
    # after a soft delete the same bytes may be uploaded again
    assert admin.delete(f"{API}/{first['id']}").status_code == 204
    assert post_file(admin).status_code == 201


def test_visibility_scoping_hides_documents_everywhere(post_file):
    shop, other_shop = make_store("shop"), make_store("shop")
    owner = client_for("warehouse", [shop.id])
    private = upload_ok(post_file, owner, files.pdf("private zebra"), visibility="private")
    store_doc = upload_ok(
        post_file, owner, files.pdf("store zebra"), visibility="store", store_id=str(shop.id)
    )
    roles_doc = upload_ok(
        post_file, owner, files.pdf("roles zebra"), visibility="roles", allowed_roles=["finance"]
    )
    staff_doc = upload_ok(post_file, owner, files.pdf("staff zebra"), visibility="staff")

    def seen(client):
        listed = {d["id"] for d in client.get(API).json()["results"]}
        found = {
            h["document"]["id"]
            for h in client.get(f"{API}/search", {"q": "zebra"}).json()["results"]
        }
        assert listed == found, "list and search must agree"
        for doc in (private, store_doc, roles_doc, staff_doc):
            direct = client.get(f"{API}/{doc['id']}").status_code
            assert (direct == 200) == (doc["id"] in listed)
            assert (client.get(f"{API}/{doc['id']}/download").status_code == 200) == (direct == 200)
        return {d["id"] for d in client.get(API).json()["results"]}

    all_ids = {private["id"], store_doc["id"], roles_doc["id"], staff_doc["id"]}
    assert seen(owner) == all_ids
    assert seen(client_for("admin")) == all_ids
    assert seen(client_for("manager")) == all_ids - {private["id"]}
    assert seen(client_for("finance")) == {roles_doc["id"], staff_doc["id"]}
    assert seen(client_for("warehouse", [shop.id])) == {store_doc["id"], staff_doc["id"]}
    assert seen(client_for("warehouse", [other_shop.id])) == {staff_doc["id"]}
    assert seen(client_for("cashier")) == {staff_doc["id"]}
    assert client_for("customer").get(f"{API}/search", {"q": "zebra"}).status_code == 403


def test_store_visibility_requires_the_uploaders_own_store(post_file):
    shop, other = make_store("shop"), make_store("shop")
    floor = client_for("warehouse", [shop.id])
    r = post_file(floor, files.pdf("x"), visibility="store", store_id=str(other.id))
    assert r.status_code == 403
    manager = client_for("manager")
    assert (
        post_file(manager, files.pdf("y"), visibility="store", store_id=str(other.id)).status_code
        == 201
    )


def test_search_input_cannot_break_the_query(post_file):
    admin = client_for("admin")
    upload_ok(post_file, admin, files.pdf("quarterly report"))
    for q in ['"', "' OR 1=1 --", "a AND", "NEAR(a b)", "col:val", "(((", "*", "title:*", "\\"]:
        r = admin.get(f"{API}/search", {"q": q})
        assert r.status_code == 200, (q, r.content)
    assert admin.get(f"{API}/search", {"q": "   "}).status_code == 400  # blank
    assert admin.get(f"{API}/search", {"q": "!!!"}).json()["results"] == []  # no word tokens
    assert admin.get(f"{API}/search").status_code == 400
    assert admin.get(f"{API}/search", {"q": "a", "bogus": "1"}).status_code == 400
    assert admin.get(f"{API}/search", {"q": "quarter"}).json()["results"]


def test_update_needs_if_match_and_reindexes(post_file):
    admin = client_for("admin")
    doc = upload_ok(post_file, admin, files.pdf("quarterly report"), title="Old name")
    url = f"{API}/{doc['id']}"
    assert admin.patch(url, {"title": "New name"}, format="json").status_code == 428
    etag = admin.get(url)["ETag"]
    r = admin.patch(
        url, {"title": "Renamed contract", "kind": "contract"}, format="json", HTTP_IF_MATCH=etag
    )
    assert r.status_code == 200 and r.json()["kind"] == "contract" and r.json()["version"] == 2
    stale = admin.patch(url, {"title": "x"}, format="json", HTTP_IF_MATCH=etag)
    assert (stale.status_code, stale.json()["code"]) == (412, "VERSION_CONFLICT")
    assert admin.get(f"{API}/search", {"q": "renamed"}).json()["results"]
    assert not admin.get(f"{API}/search", {"q": "old"}).json()["results"]
    bad = admin.patch(
        url, {"visibility": "roles", "allowed_roles": []}, format="json", HTTP_IF_MATCH='"2"'
    )
    assert bad.status_code == 400


def test_only_uploader_manager_or_admin_may_change(post_file):
    owner = client_for("finance")
    doc = upload_ok(post_file, owner, visibility="staff")
    url = f"{API}/{doc['id']}"
    peer = client_for("warehouse")
    etag = peer.get(url)["ETag"]
    assert peer.get(url).json()["can_manage"] is False
    assert peer.patch(url, {"title": "x"}, format="json", HTTP_IF_MATCH=etag).status_code == 403
    assert peer.delete(url).status_code == 403
    assert peer.post(f"{url}/reprocess").status_code == 403
    assert (
        client_for("manager")
        .patch(url, {"title": "ok"}, format="json", HTTP_IF_MATCH=etag)
        .status_code
        == 200
    )
    assert owner.delete(url).status_code == 204


def test_soft_delete_removes_text_search_and_bytes_are_purged_later(post_file, settings, tmp_path):
    from datetime import timedelta

    from django.utils import timezone

    from apps.documents import services

    admin = client_for("admin")
    doc = upload_ok(post_file, admin, files.pdf("secret zebra plan"))
    assert admin.get(f"{API}/search", {"q": "zebra"}).json()["results"]
    assert admin.delete(f"{API}/{doc['id']}").status_code == 204
    assert admin.get(f"{API}/{doc['id']}").status_code == 404
    assert admin.get(f"{API}/search", {"q": "zebra"}).json()["results"] == []
    row = Document.objects.get(pk=doc["id"])
    assert row.deleted_at and row.extracted_text == ""
    assert (tmp_path / "media" / "documents" / row.storage_ref).exists()  # soft: bytes stay
    assert services.purge_deleted() == 0  # inside the retention window
    Document.objects.filter(pk=row.pk).update(deleted_at=timezone.now() - timedelta(days=31))
    assert services.purge_deleted() == 1
    assert not Document.objects.filter(pk=row.pk).exists()
    assert not (tmp_path / "media" / "documents" / row.storage_ref).exists()


def test_download_is_a_sandboxed_attachment_and_audited(post_file):
    admin = client_for("admin")
    content = files.pdf()
    doc = upload_ok(post_file, admin, content, name='in"voice/../x.pdf')
    r = admin.get(f"{API}/{doc['id']}/download")
    assert r.status_code == 200 and r.content == content
    assert r["Content-Type"] == "application/pdf"
    assert (
        r["Content-Disposition"].startswith("attachment;")
        and "/" not in r["Content-Disposition"].split("filename=")[1].split(";")[0]
    )
    assert r["X-Content-Type-Options"] == "nosniff" and "sandbox" in r["Content-Security-Policy"]
    assert r["Cache-Control"] == "private, no-store"
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {"document.uploaded", "document.downloaded"} <= actions


def test_list_filters_and_pagination(post_file):
    admin = client_for("admin")
    upload_ok(post_file, admin, files.pdf("one"), kind="contract", tags=["legal"])
    upload_ok(post_file, admin, files.pdf("two"), kind="policy")
    upload_ok(post_file, admin, files.png(), name="scan.png")
    assert len(admin.get(API).json()["results"]) == 3
    assert [d["kind"] for d in admin.get(API, {"kind": "contract"}).json()["results"]] == [
        "contract"
    ]
    assert len(admin.get(API, {"tag": "legal"}).json()["results"]) == 1
    assert [
        d["status"] for d in admin.get(API, {"status": "ocr_unavailable"}).json()["results"]
    ] == ["ocr_unavailable"]
    assert len(admin.get(API, {"mine": "true"}).json()["results"]) == 3
    assert len(client_for("manager").get(API, {"mine": "true"}).json()["results"]) == 0
    page = admin.get(API, {"page_size": 2}).json()
    assert len(page["results"]) == 2 and page["next"]
    assert admin.get(API, {"bogus": "1"}).status_code == 400
