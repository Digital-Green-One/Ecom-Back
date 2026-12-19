"""Demo notification data for local development (dev only; idempotent).

Real mail is never sent. Notifications that the order / payment / account events create are
logged as `disabled` (the Resend adapter has no key). This seeder adds a spread of other
delivery outcomes (sent, failed, retrying, skipped by preference) by running `deliver` against
a fake client instead of Resend, per-user email preferences, and a newsletter list that is
confirmed, still pending and unsubscribed (the double opt-in links are signed with the same
helpers the mailed links use)."""

import uuid
from unittest import mock

from apps.identity import contracts as identity
from apps.kernel.seeding import backdated, days_ago
from apps.notifications import newsletter, resend, services
from apps.notifications.models import NewsletterSubscriber, Notification

# (email, source, age, end state)
SUBSCRIBERS = (
    ("demo-nl-amina@example.test", "footer", 55, "confirmed"),
    ("demo-nl-bashir@example.test", "footer", 48, "confirmed"),
    ("demo-nl-chaya@example.test", "checkout", 41, "confirmed"),
    ("demo-nl-dipu@example.test", "popup", 36, "confirmed"),
    ("demo-nl-eva@example.test", "footer", 30, "confirmed"),
    ("demo-nl-farid@example.test", "checkout", 24, "confirmed"),
    ("demo-nl-gita@example.test", "popup", 19, "confirmed"),
    ("demo-nl-hasan@example.test", "footer", 14, "confirmed"),
    ("demo-nl-ishrat@example.test", "footer", 9, "pending"),
    ("demo-nl-jewel@example.test", "popup", 5, "pending"),
    ("demo-nl-kabir@example.test", "checkout", 3, "pending"),
    ("demo-nl-lima@example.test", "footer", 45, "unsubscribed"),
    ("demo-nl-munna@example.test", "popup", 27, "unsubscribed"),
)
# (customer key, order updates, payment updates, promotions)
PREFERENCES = (
    ("c02", False, True, False),
    ("c03", True, True, True),
    ("c05", True, False, True),
    ("c07", True, True, True),
    ("c09", False, False, False),
    ("customer1", True, True, True),
)
# (template, customer key or raw address, age, outcome)
LOG = (
    ("order_placed", "customer1", 12, "sent"),
    ("order_shipped", "customer1", 10, "sent"),
    ("order_delivered", "c01", 9, "sent"),
    ("payment_received", "c03", 8, "sent"),
    ("order_placed", "c05", 7, "sent"),
    ("order_cancelled", "c09", 6, "sent"),
    ("order_placed", "demo-bounce@example.test", 5, "failed"),
    ("order_shipped", "demo-flaky@example.test", 1, "retrying"),
    ("order_placed", "c02", 4, "skipped"),
    ("payment_received", "c09", 3, "skipped"),
)


class _FakeClient:
    """Answers like Resend would, without any network: a message id, or an error by address."""

    def __init__(self) -> None:
        self.sent = 0

    def send(self, to, subject, text, html, idempotency_key, unsubscribe):
        if "bounce" in to:
            raise resend.SendError("HTTP 422: recipient address rejected (demo)", False)
        if "flaky" in to:
            raise resend.SendError("HTTP 503: provider unavailable (demo)", True)
        self.sent += 1
        return f"demo-msg-{idempotency_key[-8:]}"


def seed_notifications(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(("subscribers", "preferences", "log_entries"), 0)

    for key, orders, payments, promos in PREFERENCES:
        pref = services.get_preferences(actors[key])
        wanted = {"order_updates": orders, "payment_updates": payments, "promotions": promos}
        if any(getattr(pref, k) != v for k, v in wanted.items()):
            services.update_preferences(actors[key], wanted)
            made["preferences"] += 1

    for email, source, age, end in SUBSCRIBERS:
        if NewsletterSubscriber.objects.filter(email=email).exists():
            continue
        with backdated(days_ago(age)):
            newsletter.subscribe(email, source)
        sub = NewsletterSubscriber.objects.get(email=email)
        if end in ("confirmed", "unsubscribed"):
            with backdated(days_ago(max(age - 1, 0), hour=13)):
                newsletter.confirm(newsletter._token(sub, newsletter.CONFIRM))
        if end == "unsubscribed":
            with backdated(days_ago(max(age - 10, 0), hour=9)):
                newsletter.unsubscribe(newsletter._token(sub, newsletter.UNSUB))
        made["subscribers"] += 1

    client = _FakeClient()
    with (
        mock.patch.object(resend, "enabled", lambda: True),
        mock.patch.object(resend, "get_client", lambda: client),
    ):
        for n, (template, who, age, _outcome) in enumerate(LOG, start=1):
            key = f"demo-seed:log:{n}"
            if Notification.objects.filter(dedupe_key=key).exists():
                continue
            user_id = actors.get(who)
            email = identity.get_email(user_id) if user_id else who
            context = {
                "number": f"DEMO-{1000 + n}",
                "currency": "BDT",
                "total": "2450.00",
                "amount": "2450.00",
            }
            with backdated(days_ago(age)):
                row = services.enqueue(
                    email or f"demo-nl-{n}@example.test", template, context, key, user_id
                )
                if row is not None and row.status == "pending":
                    services.deliver(row.pk)  # a no-op when the commit hook already delivered it
            made["log_entries"] += 1
    return made
