import logging
import sys
import threading
import uuid
from types import SimpleNamespace

import pytest
from celery.signals import before_task_publish, task_postrun, task_prerun
from django.db import transaction
from django.utils import timezone

from apps.kernel.context import get_context, reset_context, set_context
from apps.kernel.events import (
    autodiscover_handlers,
    clear_subscribers,
    subscribe,
    subscribers_for,
)
from apps.kernel.outbox import InboxEvent, OutboxEvent, publish_event
from apps.kernel.tasks import relay_outbox
from config.celery import app, inject_request_id, reset_task_context, restore_request_id

HANDLERS_MODULE = "tests.kernel.handlers"
PROBE = "autodiscover.probe"


@pytest.fixture(autouse=True)
def _clean_state():
    clear_subscribers()
    reset_context()
    yield
    clear_subscribers()
    reset_context()
    sys.modules.pop(HANDLERS_MODULE, None)


def _publish(event_type="widget.created") -> OutboxEvent:
    with transaction.atomic():
        return publish_event(event_type, 1, "widget", uuid.uuid4(), {"n": 1})


def _make_pending_again(event: OutboxEvent) -> None:
    """Eager mode already relayed the event on commit; undo that so the test relays it itself."""
    OutboxEvent.objects.filter(pk=event.pk).update(
        status="pending", published_at=None, next_attempt_at=timezone.now()
    )
    InboxEvent.objects.filter(event_id=event.pk).delete()


class FakeTask:
    def __init__(self, headers=None, eager=False, **attrs):
        self.request = SimpleNamespace(headers=headers, is_eager=eager, **attrs)


_fake_task = FakeTask


# --- the Celery app ---------------------------------------------------------------------------


def test_app_name_and_queues():
    assert app.main == "retail"
    assert sorted(q.name for q in app.conf.task_queues) == [
        "ai",
        "critical",
        "default",
        "exports",
        "notifications",
    ]
    assert app.conf.task_default_queue == "default"


def test_relay_outbox_is_a_celery_task_on_the_critical_queue():
    assert relay_outbox.name == "kernel.relay_outbox"
    assert app.amqp.router.route({}, "kernel.relay_outbox")["queue"].name == "critical"
    assert "kernel.relay_outbox" in app.tasks


def test_relay_task_has_time_limits():
    assert relay_outbox.soft_time_limit == 240
    assert relay_outbox.time_limit == 300


def test_beat_schedule_runs_the_outbox_relay_every_five_seconds_on_critical():
    entry = app.conf.beat_schedule["outbox-relay"]
    assert entry["task"] == "kernel.relay_outbox"
    assert entry["schedule"] == 5.0
    assert entry["options"]["queue"] == "critical"


def test_memory_broker_and_eager_without_redis():
    assert app.conf.broker_url == "memory://"
    assert app.conf.task_always_eager is True
    assert app.conf.task_eager_propagates is True


# --- relay task -------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_relay_outbox_apply_delivers_a_pending_event():
    calls = []
    subscribe("widget.created", 1, "c1")(calls.append)
    event = _publish()
    # eager mode already nudged the relay on commit; make the event pending again
    _make_pending_again(event)
    calls.clear()

    result = relay_outbox.apply()

    assert result.get() == 1
    assert len(calls) == 1
    assert OutboxEvent.objects.get(pk=event.pk).status == "published"


@pytest.mark.django_db(transaction=True)
def test_publish_commit_nudges_the_relay_through_celery_eagerly():
    calls = []
    subscribe("widget.created", 1, "c1")(calls.append)
    event = _publish()
    assert len(calls) == 1
    assert OutboxEvent.objects.get(pk=event.pk).status == "published"


# --- request id propagation -------------------------------------------------------------------


def test_inject_request_id_copies_current_request_id_into_headers():
    set_context(request_id="req-123")
    headers: dict = {}
    inject_request_id(headers)
    assert headers["request_id"] == "req-123"


def test_inject_request_id_skips_an_empty_request_id():
    headers: dict = {}
    inject_request_id(headers)
    assert "request_id" not in headers


def test_inject_is_bound_to_before_task_publish():
    set_context(request_id="req-signal")
    headers: dict = {}
    before_task_publish.send(sender="kernel.relay_outbox", headers=headers, body=None)
    assert headers["request_id"] == "req-signal"


def test_restore_request_id_sets_it_from_task_request_headers():
    restore_request_id(_fake_task({"request_id": "req-456"}))
    assert get_context().request_id == "req-456"


def test_restore_request_id_falls_back_to_a_request_attribute():
    restore_request_id(_fake_task(None, request_id="req-attr"))
    assert get_context().request_id == "req-attr"


def test_restore_request_id_keeps_the_context_when_no_header_is_present():
    set_context(request_id="outer")
    restore_request_id(_fake_task({}))
    assert get_context().request_id == "outer"


def test_context_is_reset_after_the_task_runs():
    task = _fake_task({"request_id": "req-789"})
    task_prerun.send(sender=task, task=task)
    assert get_context().request_id == "req-789"
    task_postrun.send(sender=task, task=task)
    assert get_context().request_id == ""


def test_eager_task_restores_the_callers_context_afterwards():
    set_context(request_id="caller", ip="10.0.0.1")
    task = _fake_task({"request_id": "other"}, eager=True)
    task_prerun.send(sender=task, task=task)
    assert get_context().request_id == "other"
    task_postrun.send(sender=task, task=task)
    assert get_context().request_id == "caller"
    assert get_context().ip == "10.0.0.1"


def test_reset_task_context_is_safe_without_a_prerun():
    set_context(request_id="x")
    reset_task_context(_fake_task())
    assert get_context().request_id == ""


def test_request_id_reaches_the_published_message():
    """A really published (non-eager) message carries the request id header."""
    app.conf.update(task_always_eager=False)
    try:
        set_context(request_id="req-wire")
        relay_outbox.apply_async()
    finally:
        app.conf.update(task_always_eager=True)
    with app.connection_for_read() as conn, conn.SimpleQueue("critical") as queue:
        message = queue.get(timeout=1)
    assert message.headers["request_id"] == "req-wire"
    assert message.headers["task"] == "kernel.relay_outbox"


# --- handler autodiscovery --------------------------------------------------------------------


def test_autodiscover_handlers_imports_handlers_modules_of_installed_apps():
    sys.modules.pop(HANDLERS_MODULE, None)
    assert subscribers_for(PROBE, 1) == []
    autodiscover_handlers()
    assert [c for c, _ in subscribers_for(PROBE, 1)] == ["autodiscover_probe"]


def test_autodiscover_handlers_twice_does_not_raise():
    sys.modules.pop(HANDLERS_MODULE, None)
    autodiscover_handlers()
    autodiscover_handlers()
    assert len(subscribers_for(PROBE, 1)) == 1


@pytest.mark.django_db(transaction=True)
def test_relay_outbox_autodiscovers_handlers_before_relaying():
    # fresh process: no subscriber registered, as in a worker that never imported the handlers
    with transaction.atomic():
        event = publish_event(PROBE, 1, "probe", uuid.uuid4(), {})
    _make_pending_again(event)
    sys.modules.pop(HANDLERS_MODULE, None)
    clear_subscribers()

    assert relay_outbox() == 1

    received = sys.modules[HANDLERS_MODULE].received
    assert [e.id for e in received] == [event.id]


def test_task_contexts_do_not_leak_between_threads():
    """Interleaved eager tasks (a.pre, b.pre, a.post, b.post) each get their own caller back."""
    a_pre, b_pre, a_post = threading.Event(), threading.Event(), threading.Event()
    results: dict[str, str] = {}
    errors: list[BaseException] = []

    def thread_a():
        try:
            set_context(request_id="caller-a")
            task = _fake_task({"request_id": "task-a"}, eager=True)
            task_prerun.send(sender=task, task=task)
            a_pre.set()
            assert b_pre.wait(5)
            task_postrun.send(sender=task, task=task)
            results["a"] = get_context().request_id
            a_post.set()
        except BaseException as exc:  # surface thread failures in the main thread
            errors.append(exc)

    def thread_b():
        try:
            set_context(request_id="caller-b")
            task = _fake_task({"request_id": "task-b"}, eager=True)
            assert a_pre.wait(5)
            task_prerun.send(sender=task, task=task)
            b_pre.set()
            assert a_post.wait(5)
            task_postrun.send(sender=task, task=task)
            results["b"] = get_context().request_id
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=thread_a), threading.Thread(target=thread_b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert not errors, errors
    assert results == {"a": "caller-a", "b": "caller-b"}


# --- a broken handlers module must be loud ----------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_broken_handlers_module_is_logged_and_leaves_the_event_pending(monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise ImportError("handlers.py failed to import")

    monkeypatch.setattr("apps.kernel.tasks.autodiscover_handlers", broken)

    with caplog.at_level(logging.WARNING, logger="apps.kernel.outbox"):
        event = _publish()  # the commit must not fail

    assert OutboxEvent.objects.get(pk=event.pk).status == "pending"
    assert any("handlers.py failed to import" in r.getMessage() for r in caplog.records)
    assert any(r.exc_info for r in caplog.records if r.name == "apps.kernel.outbox")
