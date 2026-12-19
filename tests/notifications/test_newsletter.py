import pytest

from apps.content.services import update_settings
from apps.kernel.outbox import relay_pending  # noqa: F401
from apps.notifications import newsletter
from apps.notifications.models import NewsletterSubscriber, Notification
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
SUB = "/api/v1/newsletter/subscribe"


def link_token(template):
    n = Notification.objects.filter(template=template).latest("created_at")
    return n.body_text.split("token=")[1].split()[0]


def test_single_opt_in_subscribes_and_sends_welcome_with_unsubscribe_link():
    anon = client_for(None)
    r = anon.post(SUB, {"email": " Reader@Example.com ", "source": "footer"}, format="json")
    assert (r.status_code, r.json()) == (200, {"status": "subscribed"})
    row = NewsletterSubscriber.objects.get()
    assert (row.email, row.status, row.source) == ("reader@example.com", "subscribed", "footer")
    assert anon.post(SUB, {"email": "reader@example.com"}, format="json").json() == {
        "status": "subscribed"
    }
    assert NewsletterSubscriber.objects.count() == 1
    assert Notification.objects.filter(template="newsletter_welcome").count() == 1  # no re-send
    token = link_token("newsletter_welcome")
    out = anon.post("/api/v1/newsletter/unsubscribe", {"token": token}, format="json")
    assert out.status_code == 200
    anon.post("/api/v1/newsletter/unsubscribe", {"token": token}, format="json")  # idempotent
    assert NewsletterSubscriber.objects.get().status == "unsubscribed"
    anon.post(SUB, {"email": "reader@example.com"}, format="json")  # can re-subscribe
    assert NewsletterSubscriber.objects.get().status == "subscribed"


def test_double_opt_in_needs_the_emailed_confirmation():
    update_settings(None, {"newsletter.double_opt_in": True})
    anon = client_for(None)
    assert anon.post(SUB, {"email": "a@b.co"}, format="json").json() == {
        "status": "pending_confirmation"
    }
    assert NewsletterSubscriber.objects.get().status == "pending"
    assert not Notification.objects.filter(template="newsletter_welcome").exists()
    token = link_token("newsletter_confirm")
    assert anon.post("/api/v1/newsletter/confirm", {"token": token}, format="json").json() == {
        "status": "subscribed"
    }
    assert (
        anon.post("/api/v1/newsletter/confirm", {"token": token}, format="json").status_code == 200
    )
    assert Notification.objects.filter(template="newsletter_welcome").count() == 1
    # an existing confirmed address gets the same answer and no new mail
    assert anon.post(SUB, {"email": "a@b.co"}, format="json").json() == {
        "status": "pending_confirmation"
    }
    assert NewsletterSubscriber.objects.get().status == "subscribed"


def test_tokens_are_purpose_bound_and_tamper_proof():
    anon = client_for(None)
    anon.post(SUB, {"email": "x@y.co"}, format="json")
    sub = NewsletterSubscriber.objects.get()
    unsub = newsletter._token(sub, "unsub")
    assert (
        anon.post("/api/v1/newsletter/confirm", {"token": unsub}, format="json").json()["code"]
        == "INVALID_NEWSLETTER_TOKEN"
    )
    assert (
        anon.post(
            "/api/v1/newsletter/unsubscribe", {"token": unsub + "x"}, format="json"
        ).status_code
        == 400
    )
    assert anon.post("/api/v1/newsletter/unsubscribe", {}, format="json").status_code == 400


def test_validation_and_throttle():
    anon = client_for(None)
    assert anon.post(SUB, {"email": "nope"}, format="json").status_code == 400
    codes = [anon.post(SUB, {"email": f"u{i}@x.co"}, format="json").status_code for i in range(12)]
    assert 429 in codes and codes[0] == 200


def test_admin_list_is_staff_only_and_filterable():
    anon = client_for(None)
    for e in ("a@x.co", "b@x.co"):
        anon.post(SUB, {"email": e}, format="json")
    mgr = client_for("manager")
    assert len(mgr.get("/api/v1/newsletter/subscribers").json()["results"]) == 2
    assert [
        r["email"] for r in mgr.get("/api/v1/newsletter/subscribers?q=b@").json()["results"]
    ] == ["b@x.co"]
    assert mgr.get("/api/v1/newsletter/stats").json() == {
        "pending": 0,
        "subscribed": 2,
        "unsubscribed": 0,
    }
    for who in ("customer", "support", None):
        assert client_for(who).get("/api/v1/newsletter/subscribers").status_code in (401, 403)
