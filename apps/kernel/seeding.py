"""Helpers for the dev-only demo seeders (`seed_dev_data`); never imported by request-path code.

Demo data should look 60 days old, not created a second ago. The seeders drive the real services
(so ledgers, audit rows and invariants are honoured), then date the rows those calls just made:

    with backdated(days_ago(12), (Order, "placed_at", "created_at")):
        orders.place_order(...)          # outbox events + the listed fields move to 12 days ago

`deferred_relay` stops the outbox relay from firing on every commit, so the events a block
publishes can be re-dated *before* handlers (accounting journals, notifications) consume them;
`relay_all` then drains the outbox. Append-only tables (audit log, stock movements) are never
touched.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest import mock

from django.apps import apps
from django.db import connection
from django.db.models import Case, F, Value, When
from django.utils import timezone

from apps.kernel import outbox
from apps.kernel.events import autodiscover_handlers
from apps.kernel.outbox import DEAD, PENDING, OutboxEvent

HISTORY_DAYS = 60


def days_ago(days: int, hour: int = 11, minute: int = 0) -> datetime:
    """A point `days` days before today at hour:minute local (settings) time."""
    base = timezone.localtime(timezone.now()).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    return base - timedelta(days=days)


def rng(seed: str) -> random.Random:
    """A deterministic random source: the same seed string always yields the same draws."""
    return random.Random(seed)  # noqa: S311 - demo data, not security


@contextmanager
def deferred_relay() -> Iterator[None]:
    """No relay kick on commit inside the block (events stay pending until `relay_all`)."""
    with mock.patch.object(outbox, "_kick_relay", lambda: None):
        yield


def relay_all(max_rounds: int = 50) -> int:
    """Drain the outbox (handlers may publish more events); returns how many were delivered."""
    autodiscover_handlers()
    total = 0
    for _ in range(max_rounds):
        done = outbox.relay_pending(batch_size=500)
        total += done
        if not done:
            break
    return total


def outbox_problems() -> dict[str, int]:
    """Counts of undelivered (`pending`) and `dead` events; both must be 0 after a seed."""
    return {
        "pending": OutboxEvent.objects.filter(status=PENDING).count(),
        "dead": OutboxEvent.objects.filter(status=DEAD).count(),
    }


LIFECYCLE_FIELDS = frozenset(
    {
        "sent_at", "paid_at", "decided_at", "completed_at", "submitted_at", "approved_at",
        "moderated_at", "hidden_at", "finalized_at", "dispatched_at", "confirmed_at",
        "unsubscribed_at", "closed_at", "captured_at", "processed_at", "at",
    }
)  # fmt: skip


def _append_only_tables() -> set[str]:
    """Tables guarded by UPDATE-forbidding triggers (audit log, stock movements, ledgers...)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT DISTINCT tbl_name FROM sqlite_master WHERE type = 'trigger'")
        return {row[0] for row in cursor.fetchall()}


def _restamp_rows(start: datetime, when: datetime) -> None:
    """Move every mutable row created or changed since `start` to `when`: `created_at`-style
    columns of new rows, `updated_at` and the lifecycle timestamps (`paid_at`, ...) set inside
    the block. Append-only tables and unrelated timestamps (`starts_at`, `expires_at`) stay."""
    frozen = _append_only_tables()
    for model in apps.get_models():
        meta = model._meta
        if meta.db_table in frozen or meta.proxy or meta.swapped or model is OutboxEvent:
            continue
        fields = {
            f.name: f for f in meta.concrete_fields if f.get_internal_type() == "DateTimeField"
        }
        if not fields:
            continue
        created = [n for n, f in fields.items() if getattr(f, "auto_now_add", False)]
        if created:
            model._base_manager.filter(**{f"{created[0]}__gte": start}).update(
                **dict.fromkeys(created, when)
            )
        touched = [n for n, f in fields.items() if getattr(f, "auto_now", False)]
        lifecycle = [n for n in fields if n in LIFECYCLE_FIELDS]
        if touched:
            changes = {n: Value(when) for n in touched}
            for name in lifecycle:
                changes[name] = Case(
                    When(**{f"{name}__gte": start}, then=Value(when)),
                    default=F(name),
                    output_field=fields[name],
                )
            model._base_manager.filter(**{f"{touched[0]}__gte": start}).update(**changes)


@contextmanager
def backdated(when: datetime, *, relay: bool = True) -> Iterator[None]:
    """Date everything the block does at `when`.

    The outbox events it publishes are moved to `when` first, then (with `relay`) delivered, so
    accounting journals take that date and notification rows are created inside the block; after
    that every mutable row created or changed since the block began is restamped (see
    `_restamp_rows`). Append-only tables (audit log, stock movements, ledgers) keep real time.
    """
    start = timezone.now()
    yield
    OutboxEvent.objects.filter(occurred_at__gte=start).update(occurred_at=when)
    if relay:
        relay_all()
    _restamp_rows(start, when)
