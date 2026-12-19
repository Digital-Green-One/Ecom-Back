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

from django.db import models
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


@contextmanager
def backdated(when: datetime, *fields: tuple[type[models.Model], str, ...]) -> Iterator[None]:
    """Date everything the block creates at `when`.

    Outbox events always move (so accounting journals take the event's date). For each
    `(Model, field, ...)` the rows of that model created inside the block (by `created_at`) get
    every listed field set to `when`, but only where it is already set (an unset `paid_at` stays
    unset). Only for mutable tables.
    """
    start = timezone.now()
    try:
        yield
    finally:
        OutboxEvent.objects.filter(occurred_at__gte=start).update(occurred_at=when)
        for model, *names in fields:
            pks = list(model.objects.filter(created_at__gte=start).values_list("pk", flat=True))
            rows = model.objects.filter(pk__in=pks)
            for name in names:
                if name != "created_at" and model._meta.get_field(name).null:
                    rows.filter(**{f"{name}__isnull": False}).update(**{name: when})
                else:
                    rows.update(**{name: when})
