import threading
import uuid
from datetime import timedelta

import pytest
from django.db import connection, models, transaction
from django.utils import timezone
from rest_framework.test import APIRequestFactory

from apps.kernel.api.idempotency import IdempotentMixin, build_scope
from apps.kernel.errors import ApiError
from apps.kernel.idempotency import (
    IdempotencyConflict,
    IdempotencyInProgress,
    IdempotencyKey,
    IdempotentResult,
    hash_request,
    run_idempotent,
)

pytestmark = pytest.mark.db


class Counter:
    def __init__(self, result=None):
        self.calls = 0
        self.result = result or IdempotentResult(201, {"ok": True}, {})

    def __call__(self):
        self.calls += 1
        return self.result


def test_hash_request_is_sha256_hex_and_input_sensitive():
    digest = hash_request("POST", "/api/v1/x", b"{}")
    assert len(digest) == 64
    assert digest == hash_request("POST", "/api/v1/x", b"{}")
    assert digest != hash_request("POST", "/api/v1/x", b"{ }")
    assert digest != hash_request("PUT", "/api/v1/x", b"{}")
    assert digest != hash_request("POST", "/api/v1/y", b"{}")


def test_run_idempotent_replays_completed_response(db):
    fn = Counter()
    first = run_idempotent("s", "k1", "h", fn)
    second = run_idempotent("s", "k1", "h", fn)
    assert fn.calls == 1
    assert first == second == IdempotentResult(201, {"ok": True}, {})
    row = IdempotencyKey.objects.get(scope="s", key="k1")
    assert row.state == "completed"
    assert row.expires_at > timezone.now() + timedelta(hours=23)


def test_same_key_different_scope_is_independent(db):
    fn = Counter()
    run_idempotent("s1", "k", "h", fn)
    run_idempotent("s2", "k", "h", fn)
    assert fn.calls == 2


def test_same_key_different_hash_conflicts(db):
    fn = Counter()
    run_idempotent("s", "k", "h1", fn)
    with pytest.raises(IdempotencyConflict) as exc:
        run_idempotent("s", "k", "h2", fn)
    assert (exc.value.code, exc.value.status) == ("IDEMPOTENCY_KEY_REUSED", 409)
    assert fn.calls == 1


def test_in_progress_key_rejects_second_call(db):
    outer = Counter()
    inner_errors = []

    def fn():
        outer.calls += 1
        try:
            run_idempotent("s", "k", "h", outer)
        except IdempotencyInProgress as exc:
            inner_errors.append(exc)
        return IdempotentResult(200, {}, {})

    run_idempotent("s", "k", "h", fn)
    assert len(inner_errors) == 1
    assert (inner_errors[0].code, inner_errors[0].status) == ("IDEMPOTENCY_IN_PROGRESS", 409)
    assert outer.calls == 1


def test_in_progress_with_different_hash_conflicts(db):
    errors = []

    def fn():
        try:
            run_idempotent("s", "k", "other", Counter())
        except ApiError as exc:
            errors.append(exc)
        return IdempotentResult(200, {}, {})

    run_idempotent("s", "k", "h", fn)
    assert [type(e) for e in errors] == [IdempotencyConflict]


def test_failed_fn_releases_key(db):
    def boom():
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError):
        run_idempotent("s", "k", "h", boom)
    assert not IdempotencyKey.objects.filter(scope="s", key="k").exists()

    fn = Counter()
    run_idempotent("s", "k", "h", fn)
    assert fn.calls == 1


def test_expired_key_is_treated_as_absent(db):
    fn = Counter()
    run_idempotent("s", "k", "h1", fn)
    IdempotencyKey.objects.filter(scope="s", key="k").update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    run_idempotent("s", "k", "h2", fn)  # different hash: no conflict, key expired
    assert fn.calls == 2
    assert IdempotencyKey.objects.get(scope="s", key="k").request_hash == "h2"


@pytest.mark.django_db(transaction=True)
def test_in_progress_row_is_committed_before_fn_runs():
    """With real commits another connection (thread) sees the in_progress row and is rejected."""
    seen: dict = {}

    def other_connection():
        try:
            run_idempotent("s", "k", "h", Counter())
        except IdempotencyInProgress as exc:
            seen["error"] = exc
        finally:
            connection.close()

    def fn():
        thread = threading.Thread(target=other_connection)
        thread.start()
        thread.join()
        return IdempotentResult(200, {"done": True}, {})

    assert run_idempotent("s", "k", "h", fn) == IdempotentResult(200, {"done": True}, {})
    assert isinstance(seen.get("error"), IdempotencyInProgress)


def _make_view():
    from rest_framework.response import Response
    from rest_framework.views import APIView

    class View(IdempotentMixin, APIView):
        authentication_classes: list = []
        permission_classes: list = []
        allow_anonymous = True
        calls = 0

        def handle_idempotent(self, request):
            type(self).calls += 1
            return Response({"n": type(self).calls}, status=201)

    return View


def test_idempotent_mixin_requires_header():
    view = _make_view().as_view()
    request = APIRequestFactory().post("/x", {"a": 1}, format="json")
    response = view(request)
    assert (response.status_code, response.data["code"]) == (400, "IDEMPOTENCY_KEY_REQUIRED")


def test_idempotent_mixin_replays_response(db):
    view_cls = _make_view()
    view = view_cls.as_view()
    factory = APIRequestFactory()

    def post(body):
        return view(factory.post("/x", body, format="json", HTTP_IDEMPOTENCY_KEY="abc"))

    first = post({"a": 1})
    second = post({"a": 1})
    assert (first.status_code, first.data) == (201, {"n": 1})
    assert (second.status_code, second.data) == (201, {"n": 1})
    assert view_cls.calls == 1

    conflict = post({"a": 2})
    assert (conflict.status_code, conflict.data["code"]) == (409, IdempotencyConflict().code)


def _post_with_key(view, key, path="/x"):
    request = APIRequestFactory().post(path, {"a": 1}, format="json", HTTP_IDEMPOTENCY_KEY=key)
    return view(request)


def test_idempotent_mixin_accepts_255_char_key(db):
    response = _post_with_key(_make_view().as_view(), "k" * 255)
    assert response.status_code == 201


@pytest.mark.parametrize("key", ["k" * 256, "bad\x00key", "bad\nkey", "café"])
def test_idempotent_mixin_rejects_invalid_key(key):
    response = _post_with_key(_make_view().as_view(), key)
    assert (response.status_code, response.data["code"]) == (400, "IDEMPOTENCY_KEY_INVALID")


def test_build_scope_is_readable_when_short():
    assert build_scope("u1", "POST", "/api/v1/x") == "u1:POST:/api/v1/x"
    assert build_scope(None, "POST", "/api/v1/x") == "anon:POST:/api/v1/x"


def test_build_scope_hashes_long_paths_deterministically():
    user_id = uuid.uuid4()
    long_a = "/" + "a" * 2000
    long_b = "/" + "b" * 2000
    scope_a = build_scope(user_id, "DELETE", long_a)
    assert len(scope_a) <= 255
    assert scope_a == build_scope(user_id, "DELETE", long_a)
    assert scope_a != build_scope(user_id, "DELETE", long_b)
    assert scope_a.startswith(f"{user_id}:DELETE:")


def test_idempotent_mixin_works_with_very_long_path(db):
    view = _make_view().as_view()
    path = "/" + "p" * 2000
    assert _post_with_key(view, "abc", path).status_code == 201
    assert len(IdempotencyKey.objects.get(key="abc").scope) <= 255


def test_idempotent_mixin_replays_decimal_body_as_string(db):
    from decimal import Decimal

    from rest_framework.response import Response
    from rest_framework.views import APIView

    class View(IdempotentMixin, APIView):
        authentication_classes: list = []
        permission_classes: list = []
        allow_anonymous = True

        def handle_idempotent(self, request):
            return Response({"amount": Decimal("5.00")}, status=201)

    view = View.as_view()
    factory = APIRequestFactory()
    first = view(factory.post("/d", {"a": 1}, format="json", HTTP_IDEMPOTENCY_KEY="dec"))
    second = view(factory.post("/d", {"a": 1}, format="json", HTTP_IDEMPOTENCY_KEY="dec"))
    assert first.data == second.data == {"amount": "5.00"}
    assert IdempotencyKey.objects.get(key="dec").response_body == {"amount": "5.00"}


def test_run_idempotent_normalises_body(db):
    from decimal import Decimal

    result = run_idempotent(
        "s", "kd", "h", lambda: IdempotentResult(200, {"v": Decimal("1.5")}, {})
    )
    assert result.body == {"v": "1.5"}


def test_domain_write_and_completion_commit_together(db, monkeypatch):
    from tests.kernel.models import Widget

    real_update = models.QuerySet.update
    fail = {"on": True}

    def flaky_update(self, **kwargs):
        if fail["on"] and kwargs.get("state") == "completed":
            raise RuntimeError("completion failed")
        return real_update(self, **kwargs)

    monkeypatch.setattr(models.QuerySet, "update", flaky_update)

    def fn():
        Widget.objects.create(name="w")
        return IdempotentResult(201, {"ok": True}, {})

    with pytest.raises(RuntimeError, match="completion failed"):
        run_idempotent("s", "k", "h", fn)
    assert not Widget.objects.exists()
    assert not IdempotencyKey.objects.filter(scope="s", key="k").exists()

    fail["on"] = False
    assert run_idempotent("s", "k", "h", fn).status == 201
    assert Widget.objects.count() == 1


def test_replay_restores_location_header(db):
    fn = Counter(
        IdempotentResult(201, {"ok": True}, {"Location": "/x/1", "X-Other": "no"}),
    )
    first = run_idempotent("s", "k", "h", fn)
    second = run_idempotent("s", "k", "h", fn)
    assert fn.calls == 1
    assert first.headers == second.headers == {"Location": "/x/1"}
    assert IdempotencyKey.objects.get(scope="s", key="k").response_headers == {"Location": "/x/1"}


def test_mixin_replay_sets_location_header(db):
    from rest_framework.response import Response
    from rest_framework.views import APIView

    class View(IdempotentMixin, APIView):
        authentication_classes: list = []
        permission_classes: list = []
        allow_anonymous = True

        def handle_idempotent(self, request):
            return Response({"id": 1}, status=201, headers={"Location": "/things/1"})

    view = View.as_view()
    factory = APIRequestFactory()
    first = view(factory.post("/l", {"a": 1}, format="json", HTTP_IDEMPOTENCY_KEY="loc"))
    second = view(factory.post("/l", {"a": 1}, format="json", HTTP_IDEMPOTENCY_KEY="loc"))
    assert first["Location"] == second["Location"] == "/things/1"


def test_replay_body_is_json_normalised_once(db):
    from decimal import Decimal

    fn = Counter(IdempotentResult(201, {"amount": Decimal("5.00")}, {}))
    first = run_idempotent("s", "k", "h", fn)
    second = run_idempotent("s", "k", "h", fn)
    assert first.body == second.body == {"amount": "5.00"}


def test_delete_failure_does_not_mask_original_exception(db, monkeypatch):
    def boom():
        # _claim has run; from here on the release (a queryset delete) fails
        monkeypatch.setattr(models.QuerySet, "delete", bad_delete)
        raise RuntimeError("original")

    def bad_delete(self):
        raise ConnectionError("delete failed")

    with pytest.raises(RuntimeError, match="original"):
        run_idempotent("s", "k", "h", boom)


def test_unserialisable_body_raises_and_releases_key(db):
    with pytest.raises(TypeError):
        run_idempotent("s", "k", "h", lambda: IdempotentResult(200, {"x": object()}, {}))
    assert not IdempotencyKey.objects.filter(scope="s", key="k").exists()


def test_anonymous_request_rejected_by_default(db):
    from rest_framework.response import Response
    from rest_framework.views import APIView

    class View(IdempotentMixin, APIView):
        authentication_classes: list = []
        permission_classes: list = []

        def handle_idempotent(self, request):
            return Response({}, status=201)

    response = _post_with_key(View.as_view(), "abc")
    assert (response.status_code, response.data["code"]) == (401, "UNAUTHENTICATED")
    assert not IdempotencyKey.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_post_commit_hook_failure_keeps_completed_key():
    """An on_commit hook raising after COMMIT must not delete the completed key."""

    def fn():
        IdempotencyKey.objects.create(
            scope="marker", key="domain-write", request_hash="x", expires_at=timezone.now()
        )

        def boom():
            raise RuntimeError("post-commit hook failed")

        transaction.on_commit(boom)
        return IdempotentResult(201, {"ok": True}, {})

    with pytest.raises(RuntimeError):
        run_idempotent("s", "k", "h", fn)
    assert IdempotencyKey.objects.filter(scope="marker").exists()  # domain write committed
    assert IdempotencyKey.objects.filter(scope="s", key="k", state="completed").exists()
    # a retry replays instead of repeating the write
    assert run_idempotent("s", "k", "h", Counter()) == IdempotentResult(201, {"ok": True}, {})


@pytest.mark.django_db(transaction=True)
def test_idempotent_view_publishing_event_delivers_once_and_replay_does_not_republish():
    from rest_framework.response import Response
    from rest_framework.views import APIView

    from apps.kernel.events import clear_subscribers, subscribe
    from apps.kernel.outbox import OutboxEvent, publish_event

    clear_subscribers()
    seen = []
    subscribe("idem.probe", 1, "idem_probe")(lambda event: seen.append(event.id))

    class View(IdempotentMixin, APIView):
        authentication_classes: list = []
        permission_classes: list = []
        allow_anonymous = True

        def handle_idempotent(self, request):
            publish_event("idem.probe", 1, "probe", uuid.uuid4(), {"n": 1})
            return Response({"ok": True}, status=201)

    try:
        view = View.as_view()
        first = _post_with_key(view, "evt-key")
        second = _post_with_key(view, "evt-key")
        assert (first.status_code, second.status_code) == (201, 201)
        assert OutboxEvent.objects.count() == 1
        assert len(seen) == 1
        assert OutboxEvent.objects.get().status == "published"
    finally:
        clear_subscribers()
