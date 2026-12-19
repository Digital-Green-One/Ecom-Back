"""Newsletter subscriptions. Subscribing is public and never reveals whether an address is already
on the list. With the `newsletter.double_opt_in` setting on, the address must confirm through a
signed link mailed to it; every mail carries a signed unsubscribe link (idempotent)."""

import uuid

from django.conf import settings
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone

from apps.content import contracts as content
from apps.kernel.errors import ApiError
from apps.notifications import services
from apps.notifications.models import NewsletterSubscriber, SubscriberStatus

SALT = "notifications.newsletter"
CONFIRM, UNSUB = "confirm", "unsub"


def _token(sub: NewsletterSubscriber, action: str) -> str:
    return signing.dumps({"n": str(sub.pk), "a": action}, salt=SALT)


def _link(path: str, sub: NewsletterSubscriber, action: str) -> str:
    return f"{settings.STOREFRONT_BASE_URL}{path}?token={_token(sub, action)}"


def _load(token: str, action: str) -> NewsletterSubscriber:
    try:
        data = signing.loads(token, salt=SALT)
        if data["a"] != action:
            raise ValueError
        sub = NewsletterSubscriber.objects.filter(pk=uuid.UUID(data["n"])).first()
    except (signing.BadSignature, KeyError, ValueError):
        sub = None
    if sub is None:
        raise ApiError("INVALID_NEWSLETTER_TOKEN", 400, "Invalid or expired newsletter link.")
    return sub


def _welcome(sub: NewsletterSubscriber) -> None:
    services.enqueue(
        sub.email,
        "newsletter_welcome",
        {"link": _link("/newsletter/unsubscribe", sub, UNSUB)},
        f"newsletter-welcome:{sub.pk}:{sub.confirmed_at:%Y%m%d%H%M%S}",
    )


def _ask_to_confirm(sub: NewsletterSubscriber) -> None:
    services.enqueue(
        sub.email,
        "newsletter_confirm",
        {"link": _link("/newsletter/confirm", sub, CONFIRM)},
        f"newsletter-confirm:{sub.pk}:{timezone.now():%Y%m%d}",  # at most one mail a day
    )


def subscribe(email: str, source: str = "") -> str:
    """Returns `subscribed` or `pending_confirmation`; the same answer for known and new
    addresses in the same mode, so the form cannot be used to probe the list."""
    email = email.strip().lower()
    double = bool(content.get_setting("newsletter.double_opt_in"))
    with transaction.atomic():
        try:
            with transaction.atomic():
                sub, _ = NewsletterSubscriber.objects.get_or_create(
                    email=email, defaults={"source": source[:40]}
                )
        except IntegrityError:
            sub = NewsletterSubscriber.objects.get(email=email)
        sub = NewsletterSubscriber.objects.select_for_update().get(pk=sub.pk)
        if double:
            if sub.status != SubscriberStatus.SUBSCRIBED:
                sub.status, sub.unsubscribed_at = SubscriberStatus.PENDING, None
                sub.save(update_fields=["status", "unsubscribed_at", "updated_at"])
                _ask_to_confirm(sub)
            return "pending_confirmation"
        if sub.status != SubscriberStatus.SUBSCRIBED:
            sub.status, sub.unsubscribed_at = SubscriberStatus.SUBSCRIBED, None
            sub.confirmed_at = timezone.now()
            sub.save(update_fields=["status", "unsubscribed_at", "confirmed_at", "updated_at"])
            _welcome(sub)
        return "subscribed"


def confirm(token: str) -> str:
    sub = _load(token, CONFIRM)
    with transaction.atomic():
        sub = NewsletterSubscriber.objects.select_for_update().get(pk=sub.pk)
        if sub.status == SubscriberStatus.PENDING:
            sub.status, sub.confirmed_at = SubscriberStatus.SUBSCRIBED, timezone.now()
            sub.save(update_fields=["status", "confirmed_at", "updated_at"])
            _welcome(sub)
    return sub.status


def unsubscribe(token: str) -> None:
    sub = _load(token, UNSUB)
    if sub.status != SubscriberStatus.UNSUBSCRIBED:
        NewsletterSubscriber.objects.filter(pk=sub.pk).update(
            status=SubscriberStatus.UNSUBSCRIBED,
            unsubscribed_at=timezone.now(),
            updated_at=timezone.now(),
        )


def subscribers(status: str | None = None, q: str | None = None):
    qs = NewsletterSubscriber.objects.all()
    if status:
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(email__icontains=q.strip().lower())
    return qs


def counts() -> dict[str, int]:
    out = {s.value: 0 for s in SubscriberStatus}
    for r in NewsletterSubscriber.objects.values("status").annotate(n=Count("id")):
        out[r["status"]] = r["n"]
    return out
