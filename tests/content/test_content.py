import pytest
from django.utils import timezone

from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/content"


def test_public_sees_only_published_and_active():
    mgr = client_for("manager")
    mk = lambda **kw: mgr.post(f"{API}/admin/pages", kw, format="json")  # noqa: E731
    assert mk(slug="about", title="About", body="x", published=True).status_code == 201
    assert mk(slug="draft", title="Draft").status_code == 201
    anon = client_for(None)
    assert [p["slug"] for p in anon.get(f"{API}/pages").json()] == ["about"]
    assert anon.get(f"{API}/pages/about").json()["title"] == "About"
    assert anon.get(f"{API}/pages/draft").status_code == 404
    past = (timezone.now() - timezone.timedelta(days=1)).isoformat()
    for title, ends in (("live", None), ("expired", past)):
        mgr.post(f"{API}/admin/banners", {"title": title, "image_url": "https://x.co/a.png",
                 "published": True, "ends_at": ends}, format="json")  # fmt: skip
    assert [b["title"] for b in anon.get(f"{API}/banners").json()] == ["live"]
    mgr.post(
        f"{API}/admin/faqs", {"question": "Q?", "answer": "A", "published": True}, format="json"
    )
    assert len(anon.get(f"{API}/faqs").json()) == 1


def test_staff_write_needs_role_and_if_match():
    assert (
        client_for("customer")
        .post(f"{API}/admin/pages", {"slug": "a", "title": "A"}, format="json")
        .status_code
        == 403
    )
    assert client_for(None).get(f"{API}/admin/pages").status_code == 401
    mgr = client_for("admin")
    page = mgr.post(f"{API}/admin/pages", {"slug": "t", "title": "T"}, format="json").json()
    assert (
        mgr.post(f"{API}/admin/pages", {"slug": "t", "title": "T"}, format="json").json()["code"]
        == "CONTENT_SLUG_EXISTS"
    )
    url = f"{API}/admin/pages/{page['id']}"
    assert mgr.patch(url, {"title": "N"}, format="json").status_code == 428
    ok = mgr.patch(url, {"title": "N"}, format="json", HTTP_IF_MATCH='"1"')
    assert ok.status_code == 200 and ok["ETag"] == '"2"'
    stale = mgr.patch(url, {"title": "M"}, format="json", HTTP_IF_MATCH='"1"')
    assert stale.status_code == 412
    assert mgr.get(f"{API}/admin/pages").status_code == 200


def test_delete_content_needs_role_and_is_audited():
    from apps.audit.models import AuditLog

    mgr = client_for("manager")
    page = mgr.post(f"{API}/admin/pages", {"slug": "bye", "title": "Bye"}, format="json").json()
    url = f"{API}/admin/pages/{page['id']}"
    assert client_for("support").delete(url).status_code == 403
    assert mgr.delete(url).status_code == 204
    assert mgr.delete(url).status_code == 404
    assert AuditLog.objects.filter(action="content.pages.deleted").exists()
