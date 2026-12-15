"""Celery app `retail`: configured from Django settings (CELERY_ namespace)."""

import os
from contextvars import ContextVar

from celery import Celery
from celery.signals import (
    beat_init,
    before_task_publish,
    task_postrun,
    task_prerun,
    worker_init,
    worker_process_init,
)

from apps.kernel.context import get_context, reset_context, set_context

# `config/__init__.py` imports this module first, so this default wins for EVERY entry point
# (wsgi, asgi, celery worker/beat) that starts without DJANGO_SETTINGS_MODULE. It must therefore
# be prod: dev is opt-in (set DJANGO_SETTINGS_MODULE=config.settings.dev). Only `manage.py`
# defaults to dev, and it sets that before importing anything from `config`.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")

REQUEST_ID_HEADER = "request_id"

app = Celery("retail")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@before_task_publish.connect(dispatch_uid="retail.inject_request_id")
def inject_request_id(headers: dict, **kwargs) -> None:
    """Carry the publisher's request id to the worker in the message headers."""
    request_id = get_context().request_id
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id


# Contexts that were active before each task started (a stack, nested for eager-in-eager). A
# ContextVar (immutable tuple) keeps it per thread/greenlet: a shared list would let one
# request's task pop another request's saved context.
_saved_contexts: ContextVar[tuple] = ContextVar("task_saved_contexts", default=())


@task_prerun.connect(dispatch_uid="retail.restore_request_id")
def restore_request_id(task, **kwargs) -> None:
    """Make the publisher's request id current for the duration of the task."""
    _saved_contexts.set((*_saved_contexts.get(), get_context()))
    request = task.request
    headers = getattr(request, "headers", None) or {}
    request_id = headers.get(REQUEST_ID_HEADER) or getattr(request, REQUEST_ID_HEADER, None)
    if request_id:
        set_context(request_id=request_id)


@task_postrun.connect(dispatch_uid="retail.reset_task_context")
def reset_task_context(task, **kwargs) -> None:
    """Clear the task's context. An eager task ran inside its caller, so give that back instead."""
    stack = _saved_contexts.get()
    saved = stack[-1] if stack else None
    _saved_contexts.set(stack[:-1])
    reset_context()
    if saved is not None and getattr(task.request, "is_eager", False):
        set_context(
            request_id=saved.request_id,
            actor_id=saved.actor_id,
            actor_role=saved.actor_role,
            ip=saved.ip,
        )


@worker_init.connect(dispatch_uid="retail.discover_handlers.worker")
@worker_process_init.connect(dispatch_uid="retail.discover_handlers.process")
@beat_init.connect(dispatch_uid="retail.discover_handlers.beat")
def discover_handlers(**kwargs) -> None:
    """Register event handlers in every worker/beat process (see `autodiscover_handlers`)."""
    import django

    from apps.kernel.events import autodiscover_handlers

    django.setup()
    autodiscover_handlers()
