"""System settings, collections, blog posts and videos."""

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.content import contracts
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/content"


# --- settings ----------------------------------------------------------------------------------


def test_public_settings_expose_defaults_and_only_public_keys():
    r = client_for(None).get("/api/v1/settings/public")
    assert r.status_code == 200
    values = r.json()["values"]
    assert values["site.name"] and values["newsletter.double_opt_in"] is False
    assert "support.notify_email" not in values  # private key never leaks


def test_admin_edits_settings_typed_audited_and_visible_publicly():
    admin = client_for("admin")
    r = admin.patch(
        "/api/v1/admin/settings",
        {"values": {"site.name": " Shop X ", "contact.whatsapp": "8801700000000",
                    "newsletter.double_opt_in": True, "support.notify_email": "ops@shop.test"}},
        format="json",
    )  # fmt: skip
    assert r.status_code == 200, r.content
    by_key = {s["key"]: s for s in r.json()}
    assert by_key["site.name"]["value"] == "Shop X" and by_key["site.name"]["version"] == 1
    anon = client_for(None).get("/api/v1/settings/public").json()["values"]
    assert anon["site.name"] == "Shop X" and anon["newsletter.double_opt_in"] is True
    assert "support.notify_email" not in anon
    assert contracts.get_setting("support.notify_email") == "ops@shop.test"
    log = AuditLog.objects.filter(action="content.settings.updated", entity_id="site.name").get()
    assert log.before == {"value": "Retail Platform"} and log.after == {"value": "Shop X"}
    admin.patch("/api/v1/admin/settings", {"values": {"site.name": "Shop Y"}}, format="json")
    assert {s["key"]: s for s in admin.get("/api/v1/admin/settings").json()}["site.name"][
        "version"
    ] == 2


def test_settings_validation_is_all_or_nothing_and_role_gated():
    admin = client_for("admin")
    bad = admin.patch(
        "/api/v1/admin/settings",
        {"values": {"site.name": "ok", "social.facebook": "javascript:x"}},
        format="json",
    )
    assert (bad.status_code, bad.json()["code"]) == (400, "SETTING_INVALID")
    assert contracts.get_setting("site.name") == "Retail Platform"
    for body in ({"values": {"nope": "x"}}, {"values": {"newsletter.double_opt_in": "yes"}}):
        assert admin.patch("/api/v1/admin/settings", body, format="json").status_code in (400, 404)
    assert (
        admin.patch("/api/v1/admin/settings", {"values": {"nope": 1}}, format="json").json()["code"]
        == "SETTING_NOT_FOUND"
    )
    mgr = client_for("manager")
    assert mgr.get("/api/v1/admin/settings").status_code == 200
    assert (
        mgr.patch(
            "/api/v1/admin/settings", {"values": {"site.name": "x"}}, format="json"
        ).status_code
        == 403
    )
    assert client_for("customer").get("/api/v1/admin/settings").status_code == 403
    assert client_for(None).patch("/api/v1/admin/settings", {}, format="json").status_code == 401


# --- collections -------------------------------------------------------------------------------


def test_collection_crud_with_items_if_match_and_public_visibility():
    mgr, anon = client_for("manager"), client_for(None)
    pid = str(uuid.uuid4())
    r = mgr.post(
        f"{API}/admin/collections",
        {"slug": "new-arrivals", "title": "New arrivals", "kind": "new_arrivals", "published": True,
         "items": [{"product_id": pid}, {"title": "Sale", "link_url": "/products?sale=1"}]},
        format="json",
    )  # fmt: skip
    assert r.status_code == 201, r.content
    col = r.json()
    assert [i["product_id"] for i in col["items"]] == [pid, None]
    pub = anon.get(f"{API}/collections/new-arrivals").json()
    assert len(pub["items"]) == 2 and anon.get(f"{API}/collections?kind=other").json() == []
    assert len(anon.get(f"{API}/collections").json()) == 1
    # items replace wholesale, If-Match enforced
    assert (
        mgr.patch(f"{API}/admin/collections/{col['id']}", {"items": []}, format="json").status_code
        == 428
    )
    ok = mgr.patch(
        f"{API}/admin/collections/{col['id']}", {"items": [{"product_id": pid}], "title": "Fresh"},
        format="json", HTTP_IF_MATCH=f'"{col["version"]}"',
    )  # fmt: skip
    assert ok.status_code == 200 and len(ok.json()["items"]) == 1 and ok.json()["version"] == 2
    stale = mgr.patch(
        f"{API}/admin/collections/{col['id']}", {"title": "x"}, format="json", HTTP_IF_MATCH='"1"'
    )
    assert stale.status_code == 412
    mgr.patch(
        f"{API}/admin/collections/{col['id']}",
        {"published": False},
        format="json",
        HTTP_IF_MATCH='"2"',
    )
    assert anon.get(f"{API}/collections/new-arrivals").status_code == 404
    dup = mgr.post(
        f"{API}/admin/collections", {"slug": "new-arrivals", "title": "again"}, format="json"
    )
    assert (dup.status_code, dup.json()["code"]) == (409, "CONTENT_SLUG_EXISTS")
    assert mgr.delete(f"{API}/admin/collections/{col['id']}").status_code == 204
    assert mgr.get(f"{API}/admin/collections").json()["results"] == []


def test_collection_item_validation_and_role_gate():
    mgr = client_for("manager")
    r = mgr.post(
        f"{API}/admin/collections",
        {"slug": "c", "title": "C", "items": [{"title": "no link"}]},
        format="json",
    )
    assert r.status_code == 400
    r = mgr.post(
        f"{API}/admin/collections",
        {"slug": "c", "title": "C", "items": [{"title": "t", "link_url": "javascript:x"}]},
        format="json",
    )
    assert r.status_code == 400
    assert client_for("customer").get(f"{API}/admin/collections").status_code == 403
    assert client_for(None).post(f"{API}/admin/collections", {}, format="json").status_code == 401


# --- posts & videos ----------------------------------------------------------------------------


def test_posts_publish_stamp_schedule_filters_and_summary_has_no_body():
    mgr, anon = client_for("manager"), client_for(None)
    mk = lambda **kw: mgr.post(f"{API}/admin/posts", kw, format="json")  # noqa: E731
    live = mk(
        slug="care-guide",
        title="Care guide",
        body="Wash cold",
        category="care",
        tags=["wash", "silk"],
        published=True,
    )
    assert live.status_code == 201 and live.json()["published_at"]
    mk(slug="draft", title="Draft", body="x")
    future = (timezone.now() + timedelta(days=3)).isoformat()
    mk(slug="soon", title="Soon", published=True, published_at=future)
    r = anon.get(f"{API}/posts")
    assert [p["slug"] for p in r.json()["results"]] == ["care-guide"]
    assert "body" not in r.json()["results"][0]
    assert anon.get(f"{API}/posts?category=CARE").json()["results"][0]["slug"] == "care-guide"
    assert anon.get(f"{API}/posts?tag=silk").json()["results"][0]["slug"] == "care-guide"
    assert anon.get(f"{API}/posts?tag=none").json()["results"] == []
    assert anon.get(f"{API}/posts/care-guide").json()["body"] == "Wash cold"
    assert anon.get(f"{API}/posts/draft").status_code == 404
    assert anon.get(f"{API}/posts/soon").status_code == 404
    # publishing a draft stamps the date, via PATCH with If-Match
    d = mgr.get(f"{API}/admin/posts").json()["results"]
    draft = next(p for p in d if p["slug"] == "draft")
    ok = mgr.patch(
        f"{API}/admin/posts/{draft['id']}",
        {"published": True},
        format="json",
        HTTP_IF_MATCH=f'"{draft["version"]}"',
    )
    assert ok.status_code == 200 and ok.json()["published_at"]
    assert anon.get(f"{API}/posts/draft").status_code == 200


def test_videos_public_and_staff():
    mgr, anon = client_for("manager"), client_for(None)
    mgr.post(
        f"{API}/admin/videos",
        {"title": "Lookbook", "url": "https://youtu.be/x", "published": True},
        format="json",
    )
    mgr.post(f"{API}/admin/videos", {"title": "Hidden", "url": "https://youtu.be/y"}, format="json")
    assert [v["title"] for v in anon.get(f"{API}/videos").json()] == ["Lookbook"]
    assert (
        client_for("customer")
        .post(f"{API}/admin/videos", {"title": "x", "url": "https://a.co"}, format="json")
        .status_code
        == 403
    )
