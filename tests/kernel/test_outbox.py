import logging
import uuid
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.kernel import tasks
from apps.kernel.events import EventEnvelope, clear_subscribers, subscribe
from apps.kernel.outbox import (
    InboxEvent,
    NotInTransaction,
    OutboxEvent,
    publish_event,
    relay_pending,
)

pytestmark = [pytest.mark.db, pytest.mark.django_db]

EVENT = "widget.created"


@pytest.fixture(autouse=True)
def _clean_subscribers():
    clear_subscribers()
    yield
    clear_subscribers()


class Recorder:
    """Handler that records the envelopes it receives and can be told to fail."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls: list[EventEnvelope] = []

    def __call__(self, event: EventEnvelope) -> None:
        self.calls.append(event)
        if self.fail:
            raise RuntimeError("boom")


def register(consumer: str, handler, event_type: str = EVENT, version: int = 1) -> None:
    subscribe(event_type, version, consumer)(handler)


def publish(payload=None, event_type: str = EVENT, version: int = 1) -> OutboxEvent:
    with transaction.atomic():
        return publish_event(event_type, version, "widget", uuid.uuid4(), payload or {"n": 1})


@pytest.mark.django_db(transaction=True)
def test_publish_outside_transaction_raises():
    with pytest.raises(NotInTransaction):
        publish_event(EVENT, 1, "widget", uuid.uuid4(), {})
    assert OutboxEvent.objects.count() == 0


def test_publish_writes_pending_event():
    aggregate_id = uuid.uuid4()
    with transaction.atomic():
        event = publish_event(EVENT, 2, "widget", aggregate_id, {"a": "b"})
    event.refresh_from_db()
    assert (event.type, event.version, event.aggregate_type) == (EVENT, 2, "widget")
    assert event.aggregate_id == aggregate_id
    assert event.payload == {"a": "b"}
    assert event.status == "pending"
    assert event.attempts == 0
    assert event.published_at is None


@pytest.mark.django_db(transaction=True)
def test_rolled_back_transaction_leaves_no_event():
    with pytest.raises(RuntimeError), transaction.atomic():
        publish_event(EVENT, 1, "widget", uuid.uuid4(), {})
        raise RuntimeError("rollback")
    assert OutboxEvent.objects.count() == 0


def test_relay_delivers_once_to_each_subscriber():
    a, b = Recorder(), Recorder()
    register("consumer_a", a)
    register("consumer_b", b)
    event = publish({"n": 7})

    assert relay_pending() == 1

    assert len(a.calls) == 1
    assert len(b.calls) == 1
    envelope = a.calls[0]
    assert isinstance(envelope, EventEnvelope)
    assert (envelope.id, envelope.type, envelope.version) == (event.id, EVENT, 1)
    assert envelope.aggregate_type == "widget"
    assert envelope.aggregate_id == event.aggregate_id
    assert envelope.occurred_at == event.occurred_at
    assert envelope.payload == {"n": 7}
    event.refresh_from_db()
    assert event.status == "published"
    assert event.published_at is not None
    assert InboxEvent.objects.count() == 2

    assert relay_pending() == 0
    assert len(a.calls) == 1
    assert len(b.calls) == 1


def test_only_matching_type_and_version_are_delivered():
    other_type, other_version, match = Recorder(), Recorder(), Recorder()
    register("c1", other_type, event_type="widget.deleted")
    register("c2", other_version, version=2)
    register("c3", match)
    publish()

    relay_pending()

    assert other_type.calls == [] and other_version.calls == []
    assert len(match.calls) == 1


def test_event_without_subscribers_is_published():
    event = publish()
    assert relay_pending() == 1
    event.refresh_from_db()
    assert event.status == "published"


def test_redelivery_is_idempotent():
    a = Recorder()
    register("consumer_a", a)
    event = publish()
    relay_pending()

    OutboxEvent.objects.filter(pk=event.pk).update(status="pending", published_at=None)
    relay_pending()

    assert len(a.calls) == 1
    event.refresh_from_db()
    assert event.status == "published"


def test_failing_handler_does_not_block_others_and_retries():
    """Review Focus 3: a raising handler must not lose the event, block others, or loop forever."""
    a, b = Recorder(fail=True), Recorder()
    register("consumer_a", a)
    register("consumer_b", b)
    event = publish()
    t0 = timezone.now()

    assert relay_pending(now=t0) == 0

    assert len(b.calls) == 1
    event.refresh_from_db()
    assert event.status == "pending"
    assert event.attempts == 1
    assert event.next_attempt_at == t0 + timedelta(seconds=2)
    assert "consumer_a" in event.last_error and "boom" in event.last_error
    assert "consumer_b" not in event.last_error
    # The failed subscriber's savepoint rolled back: only the successful consumer has an inbox row.
    assert list(InboxEvent.objects.values_list("consumer", flat=True)) == ["consumer_b"]

    # Not due yet: nothing is attempted.
    assert relay_pending(now=t0 + timedelta(seconds=1)) == 0
    assert len(a.calls) == 1 and len(b.calls) == 1

    # Handler A is fixed and the backoff has elapsed.
    a.fail = False
    assert relay_pending(now=t0 + timedelta(seconds=3)) == 1
    assert len(a.calls) == 2
    assert len(b.calls) == 1
    event.refresh_from_db()
    assert event.status == "published"
    assert sorted(InboxEvent.objects.values_list("consumer", flat=True)) == [
        "consumer_a",
        "consumer_b",
    ]


def test_backoff_doubles_with_each_failed_attempt():
    register("consumer_a", Recorder(fail=True))
    event = publish()
    now = timezone.now()

    for attempts, delay in [(1, 2), (2, 4), (3, 8)]:
        relay_pending(now=now)
        event.refresh_from_db()
        assert event.attempts == attempts
        assert event.next_attempt_at == now + timedelta(seconds=delay)
        now = event.next_attempt_at


def test_poison_event_becomes_dead_after_max_attempts():
    handler = Recorder(fail=True)
    register("consumer_a", handler)
    event = publish()
    now = timezone.now()

    for _ in range(3):
        assert relay_pending(max_attempts=3, now=now) == 0
        event.refresh_from_db()
        now += timedelta(hours=1)

    assert event.status == "dead"
    assert event.attempts == 3
    assert "boom" in event.last_error
    assert len(handler.calls) == 3

    # Dead events are never picked up again: no infinite loop.
    assert relay_pending(max_attempts=3, now=now + timedelta(days=30)) == 0
    assert len(handler.calls) == 3


def test_batch_size_limits_events_per_run_oldest_first():
    handler = Recorder()
    register("consumer_a", handler)
    first, second, third = publish({"i": 1}), publish({"i": 2}), publish({"i": 3})
    OutboxEvent.objects.filter(pk=first.pk).update(occurred_at=timezone.now() - timedelta(hours=2))
    OutboxEvent.objects.filter(pk=second.pk).update(occurred_at=timezone.now() - timedelta(hours=1))

    assert relay_pending(batch_size=2) == 2
    assert [e.payload["i"] for e in handler.calls] == [1, 2]
    assert OutboxEvent.objects.get(pk=third.pk).status == "pending"


def test_duplicate_subscription_is_rejected():
    register("consumer_a", Recorder())
    with pytest.raises(ValueError):
        register("consumer_a", Recorder())


@pytest.mark.postgres
def test_relay_uses_skip_locked():
    with CaptureQueriesContext(connection) as queries:
        relay_pending()
    assert any("FOR UPDATE SKIP LOCKED" in q["sql"] for q in queries.captured_queries)


def test_publish_kicks_relay_on_commit(monkeypatch, django_capture_on_commit_callbacks):
    kicks = []
    monkeypatch.setattr(tasks.relay_outbox, "delay", lambda: kicks.append(1), raising=False)

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        publish()

    assert len(callbacks) == 1
    assert kicks == [1]


def test_kick_relays_inline_when_celery_runs_eagerly(django_capture_on_commit_callbacks):
    handler = Recorder()
    register("consumer_a", handler)
    with django_capture_on_commit_callbacks(execute=True):
        event = publish()
    assert len(handler.calls) == 1
    assert OutboxEvent.objects.get(pk=event.pk).status == "published"


def test_broker_error_in_kick_is_swallowed_and_logged(
    monkeypatch, django_capture_on_commit_callbacks, caplog
):
    def broken():
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.relay_outbox, "delay", broken, raising=False)

    with caplog.at_level(logging.WARNING, logger="apps.kernel.outbox"):
        with django_capture_on_commit_callbacks(execute=True):
            event = publish()

    assert OutboxEvent.objects.filter(pk=event.pk).exists()
    assert any("broker down" in r.getMessage() for r in caplog.records)


def test_relay_outbox_task_function_relays_pending_events():
    handler = Recorder()
    register("consumer_a", handler)
    publish()
    assert tasks.relay_outbox() == 1
    assert len(handler.calls) == 1


def test_publish_event_normalises_payload_to_json():
    from decimal import Decimal

    with transaction.atomic():
        event = publish_event(EVENT, 1, "widget", uuid.uuid4(), {"amount": Decimal("5.00")})
    event.refresh_from_db()
    assert event.payload == {"amount": "5.00"}


def test_publish_event_unserialisable_payload_writes_nothing():
    with pytest.raises(TypeError), transaction.atomic():
        publish_event(EVENT, 1, "widget", uuid.uuid4(), {"bad": object()})
    assert OutboxEvent.objects.count() == 0
