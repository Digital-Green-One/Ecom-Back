"""Notification writes. `enqueue` renders and stores the email (idempotent on `dedupe_key`),
applying the user's preference; `deliver` claims a pending row (counting the attempt and leasing it,
like the outbox relay), sends outside any transaction and records the outcome. Retries are
bounded by NOTIFICATIONS_MAX_ATTEMPTS with exponential backoff.
"""

import logging
import uuid
from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.kernel.errors import ApiError
from apps.notifications import resend, templates
from apps.notifications.models import Category, EmailPreference, Notification, Status

logger = logging.getLogger(__name__)
LEASE = timedelta(minutes=5)
SALT = "notifications.unsubscribe"
PREFERENCE_FIELD = {
    "order": "order_updates",
    "payment": "payment_updates",
    "promotion": "promotions",
}


def get_preferences(user_id: uuid.UUID) -> EmailPreference:
    pref, _ = EmailPreference.objects.get_or_create(user_id=user_id)
    return pref


def update_preferences(user_id: uuid.UUID, changes: dict) -> EmailPreference:
    with transaction.atomic():
        pref = get_preferences(user_id)
        for key, value in changes.items():
            setattr(pref, key, value)
        pref.save()
    return pref


def unsubscribe_token(user_id: uuid.UUID) -> str:
    return signing.dumps({"u": str(user_id)}, salt=SALT)


def unsubscribe_url(user_id: uuid.UUID | None) -> str:
    if user_id is None:
        return ""
    base = settings.NOTIFICATIONS_PUBLIC_BASE_URL
    return f"{base}/api/v1/notifications/unsubscribe?token={unsubscribe_token(user_id)}"


def unsubscribe(token: str) -> None:
    """Switch off every optional category for the token's user (idempotent)."""
    try:
        user_id = uuid.UUID(signing.loads(token, salt=SALT)["u"])
    except (signing.BadSignature, KeyError, ValueError):
        raise ApiError("INVALID_UNSUBSCRIBE_TOKEN", 400, "Invalid unsubscribe link.") from None
    update_preferences(
        user_id, {"order_updates": False, "payment_updates": False, "promotions": False}
    )


def _allowed(user_id: uuid.UUID | None, category: str) -> bool:
    field = PREFERENCE_FIELD.get(category)  # security mail has no switch
    if field is None or user_id is None:
        return True
    return getattr(get_preferences(user_id), field)


def enqueue(
    to_email: str | None,
    template: str,
    context: dict,
    dedupe_key: str,
    user_id: uuid.UUID | None = None,
) -> Notification | None:
    """Store the rendered email and schedule its send once the surrounding transaction commits.

    Returns None when there is no address. A user who opted out gets a `skipped` row (the log
    still shows why nothing was sent). Calling again with the same `dedupe_key` returns the
    original row.
    """
    to_email = (to_email or "").strip().lower()
    if not to_email:
        return None
    existing = Notification.objects.filter(dedupe_key=dedupe_key).first()
    if existing is not None:
        return existing
    category = templates.CATEGORY[template]
    subject, text, html = templates.render(template, context)
    unsub = unsubscribe_url(user_id) if category != Category.SECURITY else ""
    if unsub:
        text += f"\n\nUnsubscribe: {unsub}"
        html += f'<p><a href="{unsub}">Unsubscribe</a></p>'
    status = Status.PENDING if _allowed(user_id, category) else Status.SKIPPED
    try:
        with transaction.atomic():
            row = Notification.objects.create(
                user_id=user_id, to_email=to_email, template=template, category=category,
                subject=subject, body_text=text, body_html=html, status=status,
                dedupe_key=dedupe_key,
            )  # fmt: skip
    except IntegrityError:
        return Notification.objects.get(dedupe_key=dedupe_key)
    if status == Status.PENDING:
        transaction.on_commit(lambda: _schedule(row.pk))
    return row


def _schedule(notification_id: uuid.UUID, countdown: int = 0) -> None:
    from apps.notifications.tasks import send_notification

    try:
        send_notification.apply_async((str(notification_id),), countdown=countdown)
    except Exception as exc:  # broker down: the periodic send_due sweep will pick it up
        logger.warning("could not schedule notification %s: %s", notification_id, exc)


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(30 * 2 ** (attempts - 1), 3600))


def deliver(notification_id: uuid.UUID, client=None) -> str:
    """Send one pending notification; returns its status afterwards. Never raises on send errors."""
    now = timezone.now()
    with transaction.atomic():
        row = (
            Notification.objects.select_for_update(skip_locked=True)
            .filter(pk=notification_id, status=Status.PENDING, next_attempt_at__lte=now)
            .first()
        )
        if row is None:
            current = Notification.objects.filter(pk=notification_id).first()
            return current.status if current else "missing"
        row.attempts += 1
        row.next_attempt_at = now + LEASE
        row.save(update_fields=["attempts", "next_attempt_at", "updated_at"])
    pending = Notification.objects.filter(pk=row.pk, status=Status.PENDING)
    if not resend.enabled():
        logger.info("email disabled (no RESEND_API_KEY): %s -> %s", row.template, row.to_email)
        pending.update(status=Status.DISABLED, last_error="")
        return Status.DISABLED
    client = client or resend.get_client()
    try:
        provider_id = client.send(
            row.to_email, row.subject, row.body_text, row.body_html, row.dedupe_key,
            unsubscribe_url(row.user_id) if row.category != Category.SECURITY else "",
        )  # fmt: skip
    except resend.SendError as exc:
        retry = exc.retryable and row.attempts < settings.NOTIFICATIONS_MAX_ATTEMPTS
        pending.update(
            status=Status.PENDING if retry else Status.FAILED,
            last_error=str(exc)[:500],
            next_attempt_at=timezone.now() + _backoff(row.attempts),
        )
        if retry:
            _schedule(row.pk, int(_backoff(row.attempts).total_seconds()))
        return Status.PENDING if retry else Status.FAILED
    pending.update(
        status=Status.SENT, provider_id=provider_id[:80], sent_at=timezone.now(), last_error=""
    )
    return Status.SENT


def send_due(limit: int = 100) -> int:
    """Sweep: attempt every pending row whose backoff/lease has elapsed."""
    ids = list(
        Notification.objects.filter(status=Status.PENDING, next_attempt_at__lte=timezone.now())
        .order_by("created_at")
        .values_list("pk", flat=True)[:limit]
    )
    for pk in ids:
        deliver(pk)
    return len(ids)
