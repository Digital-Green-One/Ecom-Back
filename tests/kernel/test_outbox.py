import logging
import uuid
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.kernel import tasks
from apps.kernel.context import get_context, reset_context, set_context
from apps.kernel.events import EventEnvelope, clear_subscribers, subscribe, subscribers_for
from apps.kernel.outbox import (
    LEASE,
    InboxEvent,
    NotInTransaction,
    OutboxEvent,
    _claim_next,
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

    OutboxEvent.objects.filter(pk=event.pk).update(
        status="pending", published_at=None, next_attempt_at=timezone.now()
    )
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


def _reloadable_handler(event):
    pass


def test_resubscribe_same_function_is_idempotent():
    import types

    # A module reload re-creates a module-level function: same __module__ and __qualname__.
    reloaded = types.FunctionType(_reloadable_handler.__code__, globals())
    assert reloaded is not _reloadable_handler
    assert reloaded.__qualname__ == _reloadable_handler.__qualname__
    register("consumer_a", _reloadable_handler)
    register("consumer_a", reloaded)  # replaces silently
    assert [h for _, h in subscribers_for(EVENT, 1)] == [reloaded]

    def other(event):
        pass

    with pytest.raises(ValueError):
        register("consumer_a", other)


def test_each_event_is_its_own_transaction():
    seen = []

    def handler(event):
        seen.append(event.payload["i"])
        if event.payload["i"] == 2:
            raise RuntimeError("boom")

    register("consumer_a", handler)
    events = [publish({"i": i}) for i in (1, 2, 3)]
    for offset, event in enumerate(events):
        OutboxEvent.objects.filter(pk=event.pk).update(
            occurred_at=timezone.now() - timedelta(hours=3 - offset)
        )

    assert relay_pending() == 2

    assert seen == [1, 2, 3]
    one, two, three = (OutboxEvent.objects.get(pk=e.pk) for e in events)
    assert one.status == "published" and three.status == "published"
    assert two.status == "pending" and two.attempts == 1


def test_worker_death_is_counted():
    event = publish()
    t0 = timezone.now()

    claimed = _claim_next(t0, max_attempts=3)  # the worker dies: never processed
    assert claimed.pk == event.pk
    event.refresh_from_db()
    assert event.attempts == 1
    # A claim is a lease (>= the task time limit), not the short retry backoff.
    assert event.next_attempt_at == t0 + LEASE
    assert _claim_next(t0 + timedelta(seconds=1), max_attempts=3) is None  # not due yet

    now = event.next_attempt_at
    for expected in (2, 3):
        assert _claim_next(now, max_attempts=3) is not None
        event.refresh_from_db()
        assert event.attempts == expected and event.status == "pending"
        now = event.next_attempt_at

    # attempts would exceed max_attempts: dead, not handed out
    assert _claim_next(now, max_attempts=3) is None
    event.refresh_from_db()
    assert event.status == "dead"
    assert event.attempts == 4


def test_failing_handler_writes_roll_back():
    def handler(event):
        OutboxEvent.objects.create(
            aggregate_type="side",
            aggregate_id=uuid.uuid4(),
            type="side.effect",
            version=1,
            payload={},
        )
        raise RuntimeError("boom")

    register("consumer_a", handler)
    publish()

    assert relay_pending() == 0

    assert not OutboxEvent.objects.filter(type="side.effect").exists()
    assert InboxEvent.objects.count() == 0


def test_ordering_tiebreak():
    order = []
    register("consumer_a", lambda e: order.append(e.id))
    when = timezone.now() - timedelta(hours=1)
    events = [publish({"i": i}) for i in range(4)]
    OutboxEvent.objects.update(occurred_at=when)

    assert relay_pending() == 4

    assert order == sorted(e.id for e in events)


def test_relay_failure_logged_with_traceback(caplog):
    register("consumer_a", Recorder(fail=True))
    publish()

    with caplog.at_level(logging.WARNING, logger="apps.kernel.outbox"):
        relay_pending()

    records = [r for r in caplog.records if r.name == "apps.kernel.outbox"]
    assert records
    assert all(r.exc_info for r in records)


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


def test_lease_uses_real_elapsed_time_in_a_long_batch(monkeypatch):
    """A handler that takes a while must not leave later claims with an already-expired lease."""
    t0 = timezone.now()
    clock = {"now": t0}
    monkeypatch.setattr(timezone, "now", lambda: clock["now"])
    stolen = []

    def handler(event):
        if event.payload["i"] == 1:
            clock["now"] = t0 + timedelta(seconds=10)
        else:  # a second worker looks for work while event 2 is in flight
            stolen.append(_claim_next(timezone.now(), max_attempts=8))

    register("consumer_a", handler)
    first, second = publish({"i": 1}), publish({"i": 2})
    OutboxEvent.objects.update(next_attempt_at=t0)  # field defaults ignore the patched clock
    OutboxEvent.objects.filter(pk=first.pk).update(occurred_at=t0 - timedelta(hours=2))
    OutboxEvent.objects.filter(pk=second.pk).update(occurred_at=t0 - timedelta(hours=1))

    assert relay_pending(now=t0) == 2

    assert stolen == [None]
    assert OutboxEvent.objects.get(pk=second.pk).attempts == 1


def test_late_loser_cannot_overwrite_published(monkeypatch):
    event = publish()

    def process(claimed):
        # another worker finished this event while we were working on it
        OutboxEvent.objects.filter(pk=claimed.pk).update(status="published")
        return ["consumer_a: boom"]

    monkeypatch.setattr("apps.kernel.outbox._process", process)

    assert relay_pending() == 0
    event.refresh_from_db()
    assert event.status == "published"
    assert event.last_error == ""


def test_soft_time_limit_stops_the_batch():
    from celery.exceptions import SoftTimeLimitExceeded

    seen = []

    def handler(event):
        seen.append(event.payload["i"])
        if event.payload["i"] == 1:
            raise SoftTimeLimitExceeded()

    register("consumer_a", handler)
    events = [publish({"i": i}) for i in (1, 2, 3)]
    for offset, event in enumerate(events):
        OutboxEvent.objects.filter(pk=event.pk).update(
            occurred_at=timezone.now() - timedelta(hours=3 - offset)
        )

    with pytest.raises(SoftTimeLimitExceeded):
        relay_pending()

    assert seen == [1]
    one, two, three = (OutboxEvent.objects.get(pk=e.pk) for e in events)
    assert one.status == "pending" and one.attempts == 1
    assert (two.attempts, three.attempts) == (0, 0)
    assert two.status == three.status == "pending"


@pytest.mark.django_db(transaction=True)
def test_events_commit_one_by_one():
    """Event 1's commit hooks fire before event 2's handler runs: separate transactions."""
    log = []
    events = [publish({"i": i}) for i in (1, 2)]  # no handlers yet: nothing delivered on commit
    OutboxEvent.objects.update(status="pending", published_at=None, next_attempt_at=timezone.now())
    for offset, event in enumerate(events):
        OutboxEvent.objects.filter(pk=event.pk).update(
            occurred_at=timezone.now() - timedelta(hours=2 - offset)
        )

    def handler(event):
        log.append(f"handler{event.payload['i']}")
        transaction.on_commit(lambda: log.append(f"commit{event.payload['i']}"))

    register("consumer_a", handler)
    assert relay_pending() == 2

    assert log == ["handler1", "commit1", "handler2", "commit2"]


def test_handler_sees_no_actor_in_eager_mode(django_capture_on_commit_callbacks):
    seen = []
    actor = uuid.uuid4()
    register("consumer_a", lambda event: seen.append(get_context()))
    set_context(request_id="req-1", actor_id=actor, actor_role="admin", ip="9.9.9.9")
    try:
        with django_capture_on_commit_callbacks(execute=True):
            publish()
        assert len(seen) == 1
        assert seen[0].actor_id is None
        assert (seen[0].actor_role, seen[0].ip) == ("", "")
        assert seen[0].request_id == "req-1"
        assert get_context().actor_id == actor  # the caller's context is back afterwards
    finally:
        reset_context()


@pytest.mark.django_db(transaction=True)
def test_handler_publishing_event_does_not_recurse(monkeypatch):
    entered = []
    real = tasks.relay_pending
    monkeypatch.setattr(
        tasks, "relay_pending", lambda *a, **kw: entered.append(1) or real(*a, **kw)
    )

    def handler_a(event):
        with transaction.atomic():
            publish_event("gadget.created", 1, "gadget", uuid.uuid4(), {"from": "a"})

    handler_b = Recorder()
    register("consumer_a", handler_a)
    register("consumer_b", handler_b, event_type="gadget.created")

    publish()  # commit kicks the relay inline (Celery runs eagerly in tests)

    assert entered == [1]
    assert len(handler_b.calls) == 1
    assert set(OutboxEvent.objects.values_list("status", flat=True)) == {"published"}
    assert OutboxEvent.objects.count() == 2


def test_lease_covers_the_task_time_limit():
    assert LEASE >= timedelta(seconds=tasks.relay_outbox.time_limit)
    assert LEASE > timedelta(seconds=tasks.relay_outbox.soft_time_limit)


def test_in_flight_event_is_not_reclaimed_by_a_later_relay():
    """A handler slower than the backoff must not be re-claimed while it is still running."""
    event = publish()
    t0 = timezone.now()
    assert _claim_next(t0, max_attempts=8).pk == event.pk  # in flight: handler not finished

    assert _claim_next(t0 + timedelta(seconds=10), max_attempts=8) is None
    assert _claim_next(t0 + LEASE - timedelta(seconds=1), max_attempts=8) is None
    event.refresh_from_db()
    assert event.attempts == 1  # no second attempt burnt


def test_failed_handler_retries_after_the_backoff_not_the_lease():
    register("consumer_a", Recorder(fail=True))
    event = publish()
    t0 = timezone.now()

    assert relay_pending(now=t0) == 0
    event.refresh_from_db()
    assert event.next_attempt_at == t0 + timedelta(seconds=2)
    assert event.next_attempt_at < t0 + LEASE

    assert _claim_next(t0 + timedelta(seconds=3), max_attempts=8) is not None  # due after backoff


def test_failed_handler_without_fixed_now_schedules_from_the_failure_time():
    register("consumer_a", Recorder(fail=True))
    event = publish()
    before = timezone.now()
    relay_pending()
    after = timezone.now()
    event.refresh_from_db()
    assert before + timedelta(seconds=2) <= event.next_attempt_at <= after + timedelta(seconds=2)


def test_published_at_is_the_publish_time_not_the_relay_start(monkeypatch):
    t0 = timezone.now()
    clock = {"now": t0}
    monkeypatch.setattr(timezone, "now", lambda: clock["now"])

    def handler(event):
        clock["now"] = t0 + timedelta(seconds=30)

    register("consumer_a", handler)
    event = publish()
    OutboxEvent.objects.update(next_attempt_at=t0)

    assert relay_pending() == 1
    event.refresh_from_db()
    assert event.published_at == t0 + timedelta(seconds=30)


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_slow_handler_is_not_run_twice_by_a_concurrent_relay(monkeypatch):
    import threading

    from django.db import connection

    started, release = threading.Event(), threading.Event()
    calls = []

    def slow(event):
        calls.append(event.id)
        started.set()
        assert release.wait(10)

    monkeypatch.setattr("apps.kernel.outbox._kick_relay", lambda: None)  # no eager inline relay
    register("consumer_a", slow)
    event = publish()

    def first_relay():
        try:
            relay_pending()
        finally:
            connection.close()

    thread = threading.Thread(target=first_relay)
    thread.start()
    assert started.wait(10)
    # Well past the 2 s first backoff, still inside the lease: the second relay finds nothing.
    assert relay_pending(now=timezone.now() + timedelta(seconds=10)) == 0
    release.set()
    thread.join(10)

    event.refresh_from_db()
    assert calls == [event.id] and event.status == "published" and event.attempts == 1


def test_distinct_closures_sharing_a_qualname_are_rejected():
    def make():
        def handler(event):
            pass

        return handler

    first, second = make(), make()
    assert first.__qualname__ == second.__qualname__ and "<locals>" in first.__qualname__
    register("consumer_a", first)
    with pytest.raises(ValueError):
        register("consumer_a", second)
    assert [h for _, h in subscribers_for(EVENT, 1)] == [first]


def test_distinct_lambdas_are_rejected():
    first, second = (lambda event: None), (lambda event: None)
    register("consumer_a", first)
    with pytest.raises(ValueError):
        register("consumer_a", second)
