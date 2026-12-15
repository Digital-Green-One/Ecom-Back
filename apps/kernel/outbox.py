"""Transactional outbox and inbox.

`publish_event` writes an `OutboxEvent` in the caller's transaction, so the event exists if and
only if the state change committed. `relay_pending` later delivers each event to its subscribers.
Delivery is at-least-once for the event but exactly-once per consumer: a consumer's `InboxEvent`
row is created in the same savepoint as its handler's effects, so it exists only if they commit.

Handlers run under a clean `RequestContext` that keeps only the request id, in eager and worker
mode alike. Handlers take the actor from the event payload, never from the ambient context.
"""

import logging
import threading
import uuid
from datetime import datetime, timedelta

from celery.exceptions import SoftTimeLimitExceeded
from django.db import models, transaction
from django.utils import timezone

from apps.kernel.context import get_context, isolated_context
from apps.kernel.events import EventEnvelope, subscribers_for
from apps.kernel.jsonutil import to_jsonable

logger = logging.getLogger(__name__)

PENDING = "pending"
PUBLISHED = "published"
DEAD = "dead"
BACKOFF_BASE_SECONDS = 2
# Time limits of the `kernel.relay_outbox` task (apps/kernel/tasks.py imports them). A claim holds
# the event for LEASE, which must cover the hard limit: a worker still running a handler is
# never re-claimed by the next beat tick. The backoff only spaces out retries after a failure.
RELAY_SOFT_TIME_LIMIT_SECONDS = 240
RELAY_TIME_LIMIT_SECONDS = 300
LEASE = timedelta(seconds=RELAY_TIME_LIMIT_SECONDS)

_relay_state = threading.local()  # `depth`: relay_pending frames running in this thread


class NotInTransaction(RuntimeError):
    """`publish_event` was called outside `transaction.atomic`."""


class OutboxEvent(models.Model):
    STATUSES = [(PENDING, "Pending"), (PUBLISHED, "Published"), (DEAD, "Dead")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    aggregate_type = models.CharField(max_length=100)
    aggregate_id = models.UUIDField()
    type = models.CharField(max_length=150)
    version = models.PositiveIntegerField()
    payload = models.JSONField()
    occurred_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=16, choices=STATUSES, default=PENDING)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    last_error = models.TextField(blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "next_attempt_at"], name="outbox_due_idx")]

    def __str__(self) -> str:
        return f"{self.type} v{self.version} [{self.status}] {self.id}"


class InboxEvent(models.Model):
    consumer = models.CharField(max_length=100)
    event_id = models.UUIDField()
    processed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["consumer", "event_id"], name="inbox_consumer_event_uniq"
            )
        ]

    def __str__(self) -> str:
        return f"{self.consumer} <- {self.event_id}"


def publish_event(
    event_type: str, version: int, aggregate_type: str, aggregate_id: uuid.UUID, payload: dict
) -> OutboxEvent:
    """Record an event in the current transaction and ask the relay to run once it commits."""
    if not transaction.get_connection().in_atomic_block:
        raise NotInTransaction("publish_event must be called inside transaction.atomic")
    payload = to_jsonable(payload)  # before any write: a TypeError leaves no row
    event = OutboxEvent.objects.create(
        type=event_type,
        version=version,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=payload,
    )
    transaction.on_commit(_kick_relay)
    return event


def _kick_relay() -> None:
    """Best-effort nudge of the relay; the transaction is already committed, so never raise.

    Does nothing while a relay runs in this thread (eager mode, or a handler that publishes): the
    running loop picks up the new event, which is due immediately, within its batch size.
    """
    if getattr(_relay_state, "depth", 0) > 0:
        return
    try:
        from apps.kernel.tasks import relay_outbox
    except ImportError:  # kernel.tasks unavailable (e.g. Celery not installed)
        logger.warning("outbox relay task is unavailable; relying on the periodic relay")
        return
    try:
        relay_outbox.delay()
    except Exception as exc:  # broker errors, or (eagerly) a failing relay/handler import
        logger.warning("could not schedule outbox relay: %s", exc, exc_info=True)


def relay_pending(batch_size: int = 100, max_attempts: int = 8, now: datetime | None = None) -> int:
    """Deliver due pending events to their subscribers; returns the number published.

    Each event is claimed in its own short transaction (which already counts the attempt and
    leases the event for `LEASE`, so no other relay takes it while a handler runs) and processed
    in another, so one failing event never rolls back its neighbours. A handler that fails
    schedules the retry `2**attempts` seconds out; a worker that dies mid-event is retried once
    its lease runs out and eventually marked dead. An event is published only when every subscriber
    succeeded; otherwise it stays pending, or becomes dead once `attempts >= max_attempts`.
    Subscribers that already succeeded are skipped on retry via their inbox row.
    """
    fixed_now = now is not None  # without one, every claim sees events published meanwhile
    now = now or timezone.now()
    started = timezone.now()
    lease_offset = timedelta(0)  # handler time elapsed so far; keeps leases in the real future
    published = 0
    _relay_state.depth = getattr(_relay_state, "depth", 0) + 1
    try:
        for _ in range(batch_size):
            if fixed_now:
                event = _claim_next(now, max_attempts, lease_offset)
            else:
                event = _claim_next(timezone.now(), max_attempts)
            if event is None:
                break
            errors = _process(event)
            lease_offset = timezone.now() - started
            # Conditional on still-pending: a late loser must not overwrite another worker's result.
            pending = OutboxEvent.objects.filter(pk=event.pk, status=PENDING)
            if not errors:
                published_at = now if fixed_now else timezone.now()
                published += pending.update(
                    status=PUBLISHED, published_at=published_at, last_error=""
                )
            else:
                status = DEAD if event.attempts >= max_attempts else PENDING
                # The claim leased the event; a failed handler retries after the backoff only.
                retry_at = (now if fixed_now else timezone.now()) + _backoff(event.attempts)
                pending.update(
                    status=status, last_error="\n".join(errors), next_attempt_at=retry_at
                )
    finally:
        _relay_state.depth -= 1
    return published


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=BACKOFF_BASE_SECONDS**attempts)


def _claim_next(
    now: datetime, max_attempts: int, lease_offset: timedelta = timedelta(0)
) -> OutboxEvent | None:
    """Claim the oldest due pending event in its own short transaction, or return None.

    The attempt is counted and the lease applied before any handler runs, so an event whose
    worker dies is retried later and, after enough claims, marked dead. An event whose new
    attempt count would exceed `max_attempts` is marked dead and skipped. `now` only decides
    what is due; the lease is `now + lease_offset + max(backoff, LEASE)`, so a long batch does
    not hand out leases that have already expired.
    """
    while True:
        with transaction.atomic():
            event = (
                OutboxEvent.objects.select_for_update(skip_locked=True)
                .filter(status=PENDING, next_attempt_at__lte=now)
                .order_by("occurred_at", "id")
                .first()
            )
            if event is None:
                return None
            event.attempts += 1
            if event.attempts > max_attempts:
                event.status = DEAD
            else:
                event.next_attempt_at = now + lease_offset + max(_backoff(event.attempts), LEASE)
            event.save(update_fields=["attempts", "status", "next_attempt_at"])
        if event.status == PENDING:
            return event


def _process(event: OutboxEvent) -> list[str]:
    """Run the event's subscribers in their own transaction; return one error per failure."""
    with isolated_context(request_id=get_context().request_id), transaction.atomic():
        return _deliver(event)


def _deliver(event: OutboxEvent) -> list[str]:
    """Run every subscriber not yet in the inbox; return one error line per failed subscriber."""
    envelope = EventEnvelope(
        id=event.id,
        type=event.type,
        version=event.version,
        aggregate_type=event.aggregate_type,
        aggregate_id=event.aggregate_id,
        occurred_at=event.occurred_at,
        payload=event.payload,
    )
    errors = []
    for consumer, handler in subscribers_for(event.type, event.version):
        if InboxEvent.objects.filter(consumer=consumer, event_id=event.id).exists():
            continue
        try:
            with transaction.atomic():  # savepoint: a failure undoes inbox row and handler writes
                InboxEvent.objects.create(consumer=consumer, event_id=event.id)
                handler(envelope)
        except SoftTimeLimitExceeded:
            raise  # stop the batch; the event stays pending and its attempt is already counted
        except Exception as exc:
            logger.warning(
                "consumer %s failed on event %s: %r", consumer, event.id, exc, exc_info=True
            )
            errors.append(f"{consumer}: {exc!r}")
    return errors
