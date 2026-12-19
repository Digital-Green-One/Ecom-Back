import base64
import email
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.google_workspace import client as gclient
from apps.google_workspace.api import throttles
from apps.google_workspace.models import MailDraft
from tests.catalog.conftest import client_for
from tests.google_workspace.conftest import API, connect, post

pytestmark = pytest.mark.django_db

MSGS = "/messages"
SEND = "/messages/send"


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def msg(id="m1", html=None, text=None, **extra):
    parts = []
    if text is not None:
        parts.append({"mimeType": "text/plain", "body": {"data": b64(text)}})
    if html is not None:
        parts.append({"mimeType": "text/html", "body": {"data": b64(html)}})
    parts.append(
        {
            "mimeType": "application/pdf",
            "filename": "invoice.pdf",
            "body": {"attachmentId": "A1", "size": 4096, "data": "SECRETBYTES"},
        }
    )
    return {
        "id": id,
        "threadId": "th1",
        "labelIds": ["INBOX", "UNREAD"],
        "snippet": "Hello there",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": "Sam <sam@vendor.example>"},
                {"name": "To", "value": "me@x.co"},
                {"name": "Subject", "value": "Invoice 42"},
                {"name": "Date", "value": "Mon, 21 Dec 2026 10:00:00 +0000"},
                {"name": "Message-ID", "value": "<abc@vendor.example>"},
            ],
            "parts": parts,
        },
        **extra,
    }


def route_inbox(google, **kw):
    google.on("GET", MSGS, {"messages": [{"id": "m1"}], "nextPageToken": "NP"})
    google.on("GET", "/messages/m1", msg("m1", text="Plain **body**", **kw))


def test_list_messages_headers_and_snippet_only(staff, google):
    route_inbox(google)
    r = staff.get(f"{API}/mail/messages?q=invoice&limit=5")
    assert r.status_code == 200
    body = r.json()
    assert body["next_page_token"] == "NP"
    row = body["results"][0]
    assert row["sender"] == "Sam <sam@vendor.example>" and row["unread"] is True
    assert "body_text" not in row
    first = google.calls[0]
    assert first[2]["q"] == "invoice" and first[2]["maxResults"] == 5
    assert google.calls[1][2]["format"] == "metadata"
    assert staff.get(f"{API}/mail/messages?label=TRASH").json()["code"] == "INVALID_FILTER"


def test_read_message_strips_html_and_exposes_attachment_metadata_only(staff, google):
    html = (
        "<html><head><style>p{color:red}</style></head><body>"
        "<script>alert(1)</script><p>Hello <b>there</b></p>"
        "<img src=x onerror=alert(2)><a href='javascript:x()'>click</a></body></html>"
    )
    google.on("GET", "/messages/m1", msg("m1", html=html))
    r = staff.get(f"{API}/mail/messages/m1")
    assert r.status_code == 200
    data = r.json()
    assert data["body_text"] == "Hello there\nclick"
    for needle in ("<", "alert", "script", "javascript", "onerror", "color:red"):
        assert needle not in data["body_text"]
    assert data["attachments"] == [
        {"filename": "invoice.pdf", "mime_type": "application/pdf", "size": 4096}
    ]
    assert "SECRETBYTES" not in r.content.decode()
    assert data["sender"].startswith("Sam") and data["labels"] == ["INBOX", "UNREAD"]
    assert google.calls[-1][2] == {"format": "full"}


def test_plain_text_part_is_preferred_and_bad_ids_rejected(staff, google):
    google.on("GET", "/messages/m2", msg("m2", text="the text", html="<p>the html</p>"))
    assert staff.get(f"{API}/mail/messages/m2").json()["body_text"] == "the text"
    assert staff.get(f"{API}/mail/messages/a%3Fb").json()["code"] == "GOOGLE_BAD_ID"


def test_reading_is_audited_without_content(staff, google):
    google.on("GET", "/messages/m1", msg("m1", text="top secret body"))
    staff.get(f"{API}/mail/messages/m1")
    entry = AuditLog.objects.get(action="google.mail.read")
    assert entry.entity_id == "m1" and "secret" not in str(entry.after or "") + str(
        entry.before or ""
    )


NEW = {
    "to": ["buyer@example.com"],
    "subject": "Order update",
    "body": "Your order shipped. SECRETBODY",
}


def create(client, **over):
    r = post(client, "mail/drafts", {**NEW, **over})
    assert r.status_code == 201, r.content
    return r.json()


def send(client, draft, token=None, key="send-1"):
    return client.post(
        f"{API}/mail/drafts/{draft['id']}/send",
        {"confirmation_token": token or draft["confirmation_token"]},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
    )


def sent_mime(google):
    raw = google.sent(SEND)[-1][3]["raw"]
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


def test_draft_is_a_preview_and_sends_nothing(staff, google):
    d = create(staff)
    assert d["status"] == "draft" and d["confirmation_token"] and d["to"] == ["buyer@example.com"]
    assert not google.sent(SEND)
    assert "confirmation_token" not in staff.get(f"{API}/mail/drafts/{d['id']}").json() or (
        staff.get(f"{API}/mail/drafts/{d['id']}").json()["confirmation_token"] is None
    )
    assert [x["id"] for x in staff.get(f"{API}/mail/drafts").json()["results"]] == [d["id"]]


def test_send_needs_the_confirmation_token(staff, google):
    google.on("POST", SEND, {"id": "gm1", "threadId": "th9"})
    d = create(staff)
    assert (
        staff.post(
            f"{API}/mail/drafts/{d['id']}/send", {}, format="json", HTTP_IDEMPOTENCY_KEY="k"
        ).status_code
        == 400
    )
    wrong = send(staff, d, token="nope")
    assert wrong.status_code == 409 and wrong.json()["code"] == "CONFIRMATION_INVALID"
    no_key = staff.post(
        f"{API}/mail/drafts/{d['id']}/send",
        {"confirmation_token": d["confirmation_token"]},
        format="json",
    )
    assert no_key.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    assert not google.sent(SEND)
    ok = send(staff, d)
    assert ok.status_code == 200 and ok.json()["gmail_message_id"] == "gm1"
    mime = sent_mime(google)
    assert mime["To"] == "buyer@example.com" and mime["Subject"] == "Order update"
    assert "SECRETBODY" in mime.get_payload(decode=True).decode()


def test_token_is_one_time_across_different_keys(staff, google):
    google.on("POST", SEND, {"id": "gm1", "threadId": "th9"})
    d = create(staff)
    assert send(staff, d, key="a").status_code == 200
    second = send(staff, d, key="b")
    assert second.status_code == 409 and second.json()["code"] == "DRAFT_ALREADY_SENT"
    assert len(google.sent(SEND)) == 1


def test_same_idempotency_key_replays_without_a_second_send(staff, google):
    google.on("POST", SEND, {"id": "gm1", "threadId": "th9"})
    d = create(staff)
    first = send(staff, d, key="same")
    again = send(staff, d, key="same")
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert len(google.sent(SEND)) == 1


def test_editing_invalidates_the_old_token_and_issues_a_new_one(staff, google):
    google.on("POST", SEND, {"id": "gm1", "threadId": "th9"})
    d = create(staff)
    edited = staff.patch(
        f"{API}/mail/drafts/{d['id']}", {"to": ["other@example.com"]}, format="json"
    ).json()
    assert edited["confirmation_token"] and edited["confirmation_token"] != d["confirmation_token"]
    stale = send(staff, d, key="s1")
    assert stale.status_code == 409 and stale.json()["code"] == "CONFIRMATION_INVALID"
    assert send(staff, edited, key="s2").status_code == 200
    assert sent_mime(google)["To"] == "other@example.com"


def test_content_changed_behind_the_token_is_detected(staff, google):
    """The token is bound to the content hash: a silent DB edit does not ride on an old token."""
    d = create(staff)
    MailDraft.objects.filter(pk=d["id"]).update(body_text="something else entirely")
    r = send(staff, d)
    assert (
        r.status_code == 409
        and r.json()["code"] == "CONFIRMATION_INVALID"
        and not google.sent(SEND)
    )


def test_token_expires_and_review_issues_a_fresh_one(staff, google):
    google.on("POST", SEND, {"id": "gm1", "threadId": "th9"})
    d = create(staff)
    MailDraft.objects.update(token_expires_at=timezone.now() - timedelta(seconds=1))
    r = send(staff, d)
    assert r.status_code == 409 and r.json()["code"] == "CONFIRMATION_EXPIRED"
    fresh = staff.post(f"{API}/mail/drafts/{d['id']}/review").json()
    assert fresh["confirmation_token"] and fresh["confirmation_token"] != d["confirmation_token"]
    assert send(staff, fresh, key="again").status_code == 200


def test_token_and_draft_are_bound_to_the_user(staff, google):
    d = create(staff)
    other = client_for("admin")
    connect(other)
    r = send(other, d, key="x")
    assert r.status_code == 404 and r.json()["code"] == "DRAFT_NOT_FOUND"
    assert other.get(f"{API}/mail/drafts/{d['id']}").status_code == 404
    assert other.delete(f"{API}/mail/drafts/{d['id']}").status_code == 404
    assert (
        other.patch(f"{API}/mail/drafts/{d['id']}", {"subject": "x"}, format="json").status_code
        == 404
    )
    assert other.get(f"{API}/mail/drafts").json()["results"] == []
    assert not google.sent(SEND)


def test_google_rejection_reverts_the_draft_and_needs_a_new_review(staff, google):
    google.on("POST", SEND, gclient.GoogleApiError(400, "invalidArgument"))
    d = create(staff)
    r = send(staff, d)
    assert r.status_code == 400 and r.json()["code"] == "GOOGLE_REJECTED"
    assert MailDraft.objects.get().status == "draft"
    assert send(staff, d, key="retry").json()["code"] == "CONFIRMATION_INVALID"  # token was spent
    google.on("POST", SEND, {"id": "gm1", "threadId": "t"})
    fresh = staff.post(f"{API}/mail/drafts/{d['id']}/review").json()
    assert send(staff, fresh, key="retry2").status_code == 200


def test_transport_failure_never_auto_resends(staff, google):
    google.on("POST", SEND, gclient.GoogleTransportError())
    d = create(staff)
    r = send(staff, d)
    assert r.status_code == 502 and r.json()["code"] == "SEND_UNCERTAIN"
    assert MailDraft.objects.get().status == "sending"
    again = send(staff, d, key="other")
    assert again.status_code == 409 and again.json()["code"] == "SEND_IN_PROGRESS"
    assert (
        staff.patch(f"{API}/mail/drafts/{d['id']}", {"subject": "y"}, format="json").status_code
        == 409
    )
    assert staff.delete(f"{API}/mail/drafts/{d['id']}").status_code == 409
    assert len(google.sent(SEND)) == 1


def test_header_injection_and_bad_recipients_rejected(staff, google):
    for bad in ("a@b.co\r\nBcc: evil@x.co", "a@b.co, c@d.co", "Name <a@b.co>", "nope", ""):
        r = post(staff, "mail/drafts", {**NEW, "to": [bad]})
        assert r.status_code == 400, bad
    r = post(staff, "mail/drafts", {**NEW, "subject": "Hi\r\nBcc: evil@x.co"})
    assert r.status_code == 400
    assert post(staff, "mail/drafts", {**NEW, "to": []}).json()["code"] == "INVALID_RECIPIENT"
    many = [f"u{i}@example.com" for i in range(51)]
    assert post(staff, "mail/drafts", {**NEW, "to": many}).status_code == 400
    assert not MailDraft.objects.exists()


def test_reply_threads_to_the_original(staff, google):
    google.on("GET", "/messages/m1", msg("m1", text="original text", references="<r0@x>"))
    google.on("POST", SEND, {"id": "gm1", "threadId": "th1"})
    d = post(
        staff, "mail/drafts", {"kind": "reply", "source_message_id": "m1", "body": "Thanks!"}
    ).json()
    assert (
        d["to"] == ["sam@vendor.example"]
        and d["subject"] == "Re: Invoice 42"
        and d["thread_id"] == "th1"
    )
    assert send(staff, d).status_code == 200
    sent = google.sent(SEND)[0]
    assert sent[3]["threadId"] == "th1"
    mime = sent_mime(google)
    assert (
        mime["In-Reply-To"] == "<abc@vendor.example>"
        and "<abc@vendor.example>" in mime["References"]
    )
    assert post(staff, "mail/drafts", {"kind": "reply", "body": "x"}).status_code == 400


def test_forward_quotes_the_original_without_attachments(staff, google):
    google.on("GET", "/messages/m1", msg("m1", text="original text"))
    d = post(
        staff,
        "mail/drafts",
        {"kind": "forward", "source_message_id": "m1", "to": ["boss@example.com"], "body": "FYI"},
    ).json()
    assert d["subject"] == "Fwd: Invoice 42" and d["thread_id"] == ""
    assert "Forwarded message" in d["body_text"] and "original text" in d["body_text"]
    assert "1 attachment(s) not forwarded" in d["body_text"]


def test_sent_content_is_dropped_and_audit_has_no_bodies(staff, google):
    google.on("POST", SEND, {"id": "gm1", "threadId": "th9"})
    d = create(staff)
    send(staff, d)
    row = MailDraft.objects.get()
    assert row.body_text == "" and row.subject == "" and row.to_addrs == [] and row.status == "sent"
    assert row.token_hash == ""
    for entry in AuditLog.objects.filter(action__startswith="google."):
        blob = f"{entry.before}{entry.after}{entry.entity_id}"
        for secret in ("SECRETBODY", "Order update", "buyer@example.com", "SECRET-"):
            assert secret not in blob, (entry.action, secret)
    assert AuditLog.objects.filter(action="google.mail.send").exists()
    assert AuditLog.objects.filter(action="google.mail.draft_create").exists()


def test_discard_and_draft_cap(staff, google, monkeypatch):
    d = create(staff)
    assert staff.delete(f"{API}/mail/drafts/{d['id']}").status_code == 204
    monkeypatch.setattr("apps.google_workspace.mail.MAX_DRAFTS", 2)
    create(staff)
    create(staff)
    assert post(staff, "mail/drafts", NEW).json()["code"] == "TOO_MANY_DRAFTS"


def test_send_is_rate_limited_per_user(staff, google, monkeypatch):
    monkeypatch.setattr(throttles.GoogleSendThrottle, "THROTTLE_RATES", {"google_send": "2/hour"})
    google.on("POST", SEND, {"id": "gm1", "threadId": "th9"})
    codes = [send(staff, create(staff), key=f"k{i}").status_code for i in range(3)]
    assert codes == [200, 200, 429]
    other = client_for("admin")
    connect(other)
    assert send(other, create(other)).status_code == 200  # the limit is per user
