import threading
import uuid

import pytest

from apps.kernel.context import RequestContext, get_context, reset_context, set_context

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


def test_default_context_is_empty():
    assert get_context() == RequestContext()


def test_set_context_merges_fields():
    actor_id = uuid.uuid4()
    set_context(request_id="r1")
    set_context(actor_id=actor_id, actor_role="staff")
    ctx = get_context()
    assert (ctx.request_id, ctx.actor_id, ctx.actor_role, ctx.ip) == ("r1", actor_id, "staff", "")


def test_set_context_rejects_unknown_field():
    with pytest.raises(TypeError):
        set_context(nope="x")


def test_reset_context():
    set_context(request_id="r1", ip="1.2.3.4")
    reset_context()
    assert get_context() == RequestContext()


def test_context_isolated_per_thread():
    set_context(request_id="main")
    seen: dict[str, str] = {}

    def worker():
        seen["before"] = get_context().request_id
        set_context(request_id="worker")
        seen["after"] = get_context().request_id

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert seen == {"before": "", "after": "worker"}
    assert get_context().request_id == "main"
