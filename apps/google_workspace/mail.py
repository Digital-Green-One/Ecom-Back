"""Gmail (`gmail.readonly` + `gmail.compose`).

Reading returns headers, snippet and a plain-text body only: HTML is reduced to text on the
server, attachments are metadata only and there is no download. Composing is two-step: a draft is
held locally and previewed; sending needs the one-time confirmation token issued with that
preview. The token is an HMAC bound to the user, the draft and the hash of its content, so any
edit invalidates it. Sending is at most once per draft: the draft is claimed (sending) with a
conditional update BEFORE Google is called, and a transport failure leaves it claimed rather than
risk a second send. Audit rows carry ids and counts, never subjects, addresses or bodies.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from html.parser import HTMLParser
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.google_workspace import client as gclient
from apps.google_workspace import connection as conn_svc
from apps.google_workspace.models import DraftKind, DraftStatus, MailDraft
from apps.kernel.errors import ApiError

BASE = gclient.GMAIL
TOKEN_TTL = timedelta(minutes=15)
DRAFT_TTL = timedelta(days=30)
MAX_DRAFTS = 100
MAX_RECIPIENTS = 50
MAX_BODY = 100_000
MAX_SHOWN_BODY = 200_000
QUOTE_LIMIT = 20_000
LABELS = {"INBOX", "SENT", "STARRED", "UNREAD", "IMPORTANT"}
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _conn(user_id: UUID):
    return conn_svc.require_feature(user_id, "gmail")


# ---- reading ---------------------------------------------------------------------------------


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "head", "title"}
    BREAK = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    text = "".join(parser.parts)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t\r\f\v]+", " ", text)).strip()


def _decode(data: str) -> str:
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    return raw.decode("utf-8", errors="replace")


def _clean(value: str, limit: int = 998) -> str:
    return _CTRL.sub("", value)[:limit]


def _walk(part: dict, texts: list[str], htmls: list[str], attachments: list[dict]) -> None:
    mime = part.get("mimeType", "")
    body = part.get("body") or {}
    filename = part.get("filename") or ""
    if filename or (body.get("attachmentId") and not mime.startswith("text/")):
        attachments.append(
            {
                "filename": _clean(filename, 255),
                "mime_type": _clean(mime, 100),
                "size": int(body.get("size") or 0),
            }
        )
    elif mime == "text/plain" and body.get("data"):
        texts.append(_decode(body["data"]))
    elif mime == "text/html" and body.get("data"):
        htmls.append(_decode(body["data"]))
    for child in part.get("parts") or []:
        _walk(child, texts, htmls, attachments)


def _headers(payload: dict) -> dict[str, str]:
    return {
        h.get("name", "").lower(): _clean(h.get("value", "")) for h in payload.get("headers", [])
    }


def parse_message(raw: dict) -> dict:
    payload = raw.get("payload") or {}
    h = _headers(payload)
    texts: list[str] = []
    htmls: list[str] = []
    attachments: list[dict] = []
    _walk(payload, texts, htmls, attachments)
    body = "\n\n".join(texts) if texts else html_to_text("\n".join(htmls))
    labels = raw.get("labelIds") or []
    return {
        "id": raw.get("id", ""),
        "thread_id": raw.get("threadId", ""),
        "from": h.get("from", ""),
        "to": h.get("to", ""),
        "cc": h.get("cc", ""),
        "subject": h.get("subject", ""),
        "date": h.get("date", ""),
        "snippet": _clean(raw.get("snippet", ""), 400),
        "unread": "UNREAD" in labels,
        "labels": labels,
        "body_text": _CTRL.sub("", body)[:MAX_SHOWN_BODY],
        "truncated": len(body) > MAX_SHOWN_BODY,
        "attachments": attachments,
        "message_id_header": h.get("message-id", ""),
        "references": h.get("references", ""),
        "reply_to": h.get("reply-to", ""),
    }


def list_messages(
    user_id: UUID, q: str = "", label: str = "INBOX", limit: int = 20, page_token: str = ""
) -> dict:
    conn = _conn(user_id)
    if label not in LABELS:
        raise ApiError("VALIDATION_ERROR", 400, "Unknown label.")
    params: dict = {"maxResults": limit, "labelIds": label}
    if q:
        params["q"] = q
    if page_token:
        params["pageToken"] = page_token
    data = conn_svc.call(conn, "GET", f"{BASE}/messages", params=params)
    rows = []
    for ref in data.get("messages", []):
        raw = conn_svc.call(
            conn,
            "GET",
            f"{BASE}/messages/{conn_svc.safe_id(ref.get('id', ''), 'message id')}",
            params={
                "format": "metadata",
                "metadataHeaders": ["From", "Subject", "Date"],
            },
        )
        m = parse_message(raw)
        rows.append(
            {k: m[k] for k in ("id", "thread_id", "from", "subject", "date", "snippet", "unread")}
        )
    conn_svc.audit_action(
        "google.mail.list", "google_connection", str(conn.pk), {"count": len(rows), "label": label}
    )
    return {"results": rows, "next_page_token": data.get("nextPageToken", "")}


def _fetch(conn, message_id: str) -> dict:
    mid = conn_svc.safe_id(message_id, "message id")
    return parse_message(
        conn_svc.call(conn, "GET", f"{BASE}/messages/{mid}", params={"format": "full"})
    )


def get_message(user_id: UUID, message_id: str) -> dict:
    conn = _conn(user_id)
    message = _fetch(conn, message_id)
    conn_svc.audit_action("google.mail.read", "google_mail_message", message_id)
    return message


# ---- drafts ----------------------------------------------------------------------------------


def _addresses(values: list[str], what: str) -> list[str]:
    out = []
    for value in values:
        value = (value or "").strip()
        try:
            if _CTRL.search(value) or any(c in value for c in " <>,;\"'") or len(value) > 254:
                raise ValidationError("bad")
            validate_email(value)
        except ValidationError:
            raise ApiError(
                "INVALID_RECIPIENT", 400, f"'{what}' holds an invalid email address."
            ) from None
        if value.lower() not in (x.lower() for x in out):
            out.append(value)
    return out


def _content(d: MailDraft) -> dict:
    return {
        "kind": d.kind,
        "to": d.to_addrs,
        "cc": d.cc_addrs,
        "bcc": d.bcc_addrs,
        "subject": d.subject,
        "body": d.body_text,
        "thread_id": d.thread_id,
        "in_reply_to": d.in_reply_to,
        "references": d.references,
    }


def content_hash(d: MailDraft) -> str:
    return hashlib.sha256(json.dumps(_content(d), sort_keys=True).encode()).hexdigest()


def _token_hash(user_id: UUID, draft_id: UUID, chash: str, token: str) -> str:
    message = f"{user_id}|{draft_id}|{chash}|{token}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def _issue_token(d: MailDraft) -> str:
    token = secrets.token_urlsafe(32)
    d.token_hash = _token_hash(d.user_id, d.pk, content_hash(d), token)
    d.token_expires_at = timezone.now() + TOKEN_TTL
    d.save(update_fields=["token_hash", "token_expires_at", "updated_at"])
    return token


def preview(d: MailDraft, token: str | None = None) -> dict:
    return {
        "id": d.pk,
        "kind": d.kind,
        "status": d.status,
        "to": d.to_addrs,
        "cc": d.cc_addrs,
        "bcc": d.bcc_addrs,
        "subject": d.subject,
        "body_text": d.body_text,
        "thread_id": d.thread_id,
        "source_message_id": d.source_message_id,
        "content_hash": content_hash(d) if d.status == DraftStatus.DRAFT else d.content_hash,
        "confirmation_token": token,
        "confirmation_expires_at": d.token_expires_at if token else None,
        "gmail_message_id": d.gmail_message_id,
        "sent_at": d.sent_at,
        "created_at": d.created_at,
        "updated_at": d.updated_at,
    }


def _own(user_id: UUID, draft_id: UUID) -> MailDraft:
    d = MailDraft.objects.filter(pk=draft_id, user_id=user_id).first()
    if d is None:
        raise ApiError("DRAFT_NOT_FOUND", 404, "Draft not found.")
    return d


def _validate(d: MailDraft) -> None:
    total = len(d.to_addrs) + len(d.cc_addrs) + len(d.bcc_addrs)
    if not d.to_addrs:
        raise ApiError("INVALID_RECIPIENT", 400, "Add at least one recipient.")
    if total > MAX_RECIPIENTS:
        raise ApiError("TOO_MANY_RECIPIENTS", 400, f"At most {MAX_RECIPIENTS} recipients.")
    if len(d.body_text) > MAX_BODY:
        raise ApiError(
            "BODY_TOO_LARGE", 400, f"The message may hold at most {MAX_BODY} characters."
        )
    if _CTRL.search(d.subject) or "\n" in d.subject or "\r" in d.subject:
        raise ApiError("VALIDATION_ERROR", 400, "The subject cannot contain line breaks.")


def _reply_recipient(source: dict) -> list[str]:
    addr = parseaddr(source["reply_to"] or source["from"])[1]
    return _addresses([addr], "to") if addr else []


def _prefixed(prefix: str, subject: str) -> str:
    if subject.lower().startswith(prefix.lower()):
        return subject
    return f"{prefix} {subject}".strip()[:255]


def create_draft(user_id: UUID, data: dict) -> dict:
    conn = _conn(user_id)
    now = timezone.now()
    MailDraft.objects.filter(user_id=user_id, updated_at__lt=now - DRAFT_TTL).exclude(
        status=DraftStatus.SENDING
    ).delete()
    if MailDraft.objects.filter(user_id=user_id).count() >= MAX_DRAFTS:
        raise ApiError("TOO_MANY_DRAFTS", 409, "Discard some drafts first.")
    kind = data.get("kind", DraftKind.NEW)
    d = MailDraft(
        user_id=user_id,
        kind=kind,
        to_addrs=_addresses(data.get("to", []), "to"),
        cc_addrs=_addresses(data.get("cc", []), "cc"),
        bcc_addrs=_addresses(data.get("bcc", []), "bcc"),
        subject=(data.get("subject") or "").strip(),
        body_text=data.get("body", ""),
    )
    if kind != DraftKind.NEW:
        source_id = data.get("source_message_id") or ""
        if not source_id:
            raise ApiError("VALIDATION_ERROR", 400, "source_message_id is required.")
        source = _fetch(conn, source_id)
        d.source_message_id = source_id
        if kind == DraftKind.REPLY:
            d.thread_id = source["thread_id"]
            d.in_reply_to = source["message_id_header"]
            d.references = " ".join(
                x for x in (source["references"], source["message_id_header"]) if x
            )[-2000:]
            if not d.to_addrs:
                d.to_addrs = _reply_recipient(source)
            d.subject = d.subject or _prefixed("Re:", source["subject"])
        else:
            d.subject = d.subject or _prefixed("Fwd:", source["subject"])
            quoted = (
                "\n\n---------- Forwarded message ----------\n"
                f"From: {source['from']}\nDate: {source['date']}\n"
                f"Subject: {source['subject']}\nTo: {source['to']}\n\n"
                f"{source['body_text'][:QUOTE_LIMIT]}"
            )
            if source["attachments"]:
                quoted += f"\n\n[{len(source['attachments'])} attachment(s) not forwarded]"
            d.body_text = f"{d.body_text}{quoted}"
    _validate(d)
    with transaction.atomic():
        d.save()
        audit.record(
            "google.mail.draft_create",
            "google_mail_draft",
            str(d.pk),
            after={
                "kind": d.kind,
                "recipients": len(d.to_addrs) + len(d.cc_addrs) + len(d.bcc_addrs),
            },
        )
    return preview(d, _issue_token(d))


def list_drafts(user_id: UUID) -> list[dict]:
    _conn(user_id)
    rows = MailDraft.objects.filter(user_id=user_id).order_by("-updated_at")[:MAX_DRAFTS]
    return [preview(d) for d in rows]


def get_draft(user_id: UUID, draft_id: UUID) -> dict:
    _conn(user_id)
    return preview(_own(user_id, draft_id))


def _editable(d: MailDraft) -> None:
    if d.status != DraftStatus.DRAFT:
        raise ApiError("DRAFT_NOT_EDITABLE", 409, "This draft was already sent or is being sent.")


def update_draft(user_id: UUID, draft_id: UUID, data: dict) -> dict:
    _conn(user_id)
    d = _own(user_id, draft_id)
    _editable(d)
    for key, attr in (("to", "to_addrs"), ("cc", "cc_addrs"), ("bcc", "bcc_addrs")):
        if key in data:
            setattr(d, attr, _addresses(data[key], key))
    if "subject" in data:
        d.subject = data["subject"].strip()
    if "body" in data:
        d.body_text = data["body"]
    _validate(d)
    with transaction.atomic():
        # Claim only while still a draft: an edit cannot slip in under a send already in flight.
        d.token_hash, d.token_expires_at = "", None
        saved = MailDraft.objects.filter(pk=d.pk, status=DraftStatus.DRAFT).update(
            to_addrs=d.to_addrs,
            cc_addrs=d.cc_addrs,
            bcc_addrs=d.bcc_addrs,
            subject=d.subject,
            body_text=d.body_text,
            token_hash="",
            token_expires_at=None,
            updated_at=timezone.now(),
        )
        if not saved:
            raise ApiError("DRAFT_NOT_EDITABLE", 409, "This draft is already being sent.")
        audit.record("google.mail.draft_update", "google_mail_draft", str(d.pk))
    d.refresh_from_db()
    return preview(d, _issue_token(d))


def review_draft(user_id: UUID, draft_id: UUID) -> dict:
    """Preview again and issue a fresh one-time confirmation token."""
    _conn(user_id)
    d = _own(user_id, draft_id)
    _editable(d)
    _validate(d)
    return preview(d, _issue_token(d))


def discard_draft(user_id: UUID, draft_id: UUID) -> None:
    _conn(user_id)
    d = _own(user_id, draft_id)
    with transaction.atomic():
        deleted = MailDraft.objects.filter(pk=d.pk).exclude(status=DraftStatus.SENDING).delete()[0]
        if not deleted:
            raise ApiError("DRAFT_NOT_EDITABLE", 409, "This draft is being sent.")
        audit.record("google.mail.draft_discard", "google_mail_draft", str(d.pk))


# ---- sending ---------------------------------------------------------------------------------


def _build_raw(d: MailDraft) -> str:
    msg = EmailMessage()
    msg["To"] = ", ".join(d.to_addrs)
    if d.cc_addrs:
        msg["Cc"] = ", ".join(d.cc_addrs)
    if d.bcc_addrs:
        msg["Bcc"] = ", ".join(d.bcc_addrs)
    msg["Subject"] = d.subject
    if d.in_reply_to:
        msg["In-Reply-To"] = d.in_reply_to
        msg["References"] = d.references or d.in_reply_to
    msg.set_content(d.body_text or "")
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def _sent_result(d: MailDraft) -> dict:
    return {
        "id": d.pk,
        "status": d.status,
        "gmail_message_id": d.gmail_message_id,
        "thread_id": d.gmail_thread_id,
        "sent_at": d.sent_at,
    }


UNCERTAIN = {"GOOGLE_UNREACHABLE", "GOOGLE_UPSTREAM_ERROR"}


def send_draft(user_id: UUID, draft_id: UUID, token: str, key: str) -> dict:
    conn = _conn(user_id)
    d = _own(user_id, draft_id)
    if d.status != DraftStatus.DRAFT and d.send_key == key:
        if d.status == DraftStatus.SENT:
            return _sent_result(d)  # replay of the request that sent it
        raise ApiError("SEND_IN_PROGRESS", 409, "This message is already being sent.")
    if d.status == DraftStatus.SENT:
        raise ApiError("DRAFT_ALREADY_SENT", 409, "This draft was already sent.")
    if d.status == DraftStatus.SENDING:
        raise ApiError("SEND_IN_PROGRESS", 409, "This message is already being sent.")
    _validate(d)
    candidate = _token_hash(user_id, d.pk, content_hash(d), token)
    claimed = MailDraft.objects.filter(
        pk=d.pk,
        user_id=user_id,
        status=DraftStatus.DRAFT,
        token_hash=candidate,
        token_expires_at__gt=timezone.now(),
    ).update(status=DraftStatus.SENDING, send_key=key, token_hash="", token_expires_at=None)
    if not claimed:
        fresh = _own(user_id, draft_id)
        if fresh.status != DraftStatus.DRAFT:
            raise ApiError("SEND_IN_PROGRESS", 409, "This message is already being sent.")
        if fresh.token_expires_at and fresh.token_expires_at <= timezone.now():
            raise ApiError(
                "CONFIRMATION_EXPIRED", 409, "The confirmation expired; review the draft again."
            )
        raise ApiError(
            "CONFIRMATION_INVALID",
            409,
            "The confirmation does not match this draft (it may have changed); review it again.",
        )
    d.refresh_from_db()
    try:
        sent = conn_svc.call(
            conn,
            "POST",
            f"{BASE}/messages/send",
            body={"raw": _build_raw(d), **({"threadId": d.thread_id} if d.thread_id else {})},
        )
    except ApiError as exc:
        if exc.code in UNCERTAIN:
            # No (usable) answer: the message may have gone out. Stay claimed; never auto-resend.
            raise ApiError(
                "SEND_UNCERTAIN",
                502,
                "Google did not confirm the send. Check your Sent folder before trying again.",
            ) from None
        MailDraft.objects.filter(pk=d.pk, status=DraftStatus.SENDING).update(
            status=DraftStatus.DRAFT, send_key=""
        )
        raise
    recipients = len(d.to_addrs) + len(d.cc_addrs) + len(d.bcc_addrs)
    chash = content_hash(d)
    with transaction.atomic():
        d.status = DraftStatus.SENT
        d.gmail_message_id = str(sent.get("id", ""))[:64]
        d.gmail_thread_id = str(sent.get("threadId", ""))[:64]
        d.sent_at = timezone.now()
        d.content_hash = chash
        d.body_text = ""  # the content is not kept once it has gone out
        d.subject = ""
        d.to_addrs, d.cc_addrs, d.bcc_addrs = [], [], []
        d.save()
        audit.record(
            "google.mail.send",
            "google_mail_draft",
            str(d.pk),
            after={
                "kind": d.kind,
                "recipients": recipients,
                "gmail_message_id": d.gmail_message_id,
                "content_hash": chash,
            },
        )
    return _sent_result(d)
