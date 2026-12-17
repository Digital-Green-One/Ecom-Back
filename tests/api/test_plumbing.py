import uuid
from types import SimpleNamespace

import pytest
from django.http import HttpResponse
from django.test import RequestFactory
from rest_framework.exceptions import NotAuthenticated

from apps.kernel.actor import Actor
from apps.kernel.api.middleware import RequestContextMiddleware
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.context import get_context
from tests.kernel.models import Widget

pytestmark = [pytest.mark.db, pytest.mark.urls("tests.api.plumbing_urls")]

PROBLEM = "application/problem+json"


def _assert_problem(response, status, code):
    assert response.status_code == status
    assert response["Content-Type"] == PROBLEM
    body = response.json()
    assert body["code"] == code
    assert body["status"] == status
    assert body["request_id"] == response["X-Request-ID"]
    assert {"type", "title", "detail", "request_id"} <= body.keys()
    return body


def test_unknown_api_url_is_problem_json_404(client):
    response = client.get("/api/v1/does-not-exist")
    _assert_problem(response, 404, "NOT_FOUND")


def test_unknown_api_url_is_404_for_any_method(client):
    _assert_problem(client.post("/api/v1/does-not-exist", {}), 404, "NOT_FOUND")


def test_http404_in_view_is_not_found(client):
    _assert_problem(client.get("/api/v1/_t/missing"), 404, "NOT_FOUND")


def test_unexpected_error_is_500_without_leaking_details(client, caplog):
    with caplog.at_level("ERROR"):
        response = client.get("/api/v1/_t/boom")
    body = _assert_problem(response, 500, "INTERNAL_ERROR")
    assert "super-secret-internal-detail" not in response.content.decode()
    assert "Traceback" not in response.content.decode()
    assert "RuntimeError" not in response.content.decode()
    record = next(r for r in caplog.records if r.levelname == "ERROR")
    assert body["request_id"] in record.getMessage()


def test_django_level_500_is_problem_json(client, caplog):
    client.raise_request_exception = False
    with caplog.at_level("ERROR"):
        response = client.get("/api/v1/_t/plain-boom")
    body = _assert_problem(response, 500, "INTERNAL_ERROR")
    assert "super-secret-internal-detail" not in response.content.decode()
    assert body["request_id"]


def test_valid_request_id_is_echoed(client):
    rid = str(uuid.uuid4())
    response = client.get("/api/v1/health", headers={"X-Request-ID": rid})
    assert response["X-Request-ID"] == rid


def test_request_id_is_echoed_in_problem_body(client):
    rid = str(uuid.uuid4())
    response = client.get("/api/v1/_t/conflict", headers={"X-Request-ID": rid})
    assert response.json()["request_id"] == rid


@pytest.mark.parametrize(
    "good", ["not-a-uuid", "12345678123456781234567812345678", "req.id_1-2", "A" * 8, "x" * 64]
)
def test_bff_style_request_id_is_echoed(client, good):
    """Same pattern as the BFF (frontend/src/lib/proxy.ts), so ids correlate across both."""
    response = client.get("/api/v1/health", headers={"X-Request-ID": good})
    assert response["X-Request-ID"] == good


# "not-a-uuid" and the 32-hex form moved to the accepted list above: they match the BFF pattern.
@pytest.mark.parametrize(
    "bad",
    ["short", "x" * 65, "x" * 500, "has space 12345", "bad/id/12345", "caf\u00e9-id-1234", ""],
)
def test_malformed_request_id_is_replaced(client, bad):
    response = client.get("/api/v1/health", headers={"X-Request-ID": bad})
    assert response["X-Request-ID"] != bad
    uuid.UUID(response["X-Request-ID"])


def test_request_id_generated_when_absent(client):
    uuid.UUID(client.get("/api/v1/health")["X-Request-ID"])


def test_context_is_reset_after_request(client):
    client.get("/api/v1/health")
    assert get_context().request_id == ""


def test_context_is_reset_when_inner_raises():
    def explode(request):
        raise RuntimeError("boom")

    middleware = RequestContextMiddleware(explode)
    with pytest.raises(RuntimeError):
        middleware(RequestFactory().get("/api/v1/x"))
    assert get_context().request_id == ""


def _context_seen_by(request):
    seen = {}

    def get_response(req):
        seen["ctx"] = get_context()
        return HttpResponse()

    RequestContextMiddleware(get_response)(request)
    return seen["ctx"]


def test_ip_is_remote_addr_by_default_and_ignores_forwarded_for():
    request = RequestFactory().get("/x", REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR="203.0.113.7")
    ctx = _context_seen_by(request)
    assert ctx.ip == "10.0.0.9"
    uuid.UUID(ctx.request_id)


def test_ip_uses_forwarded_for_with_trusted_proxy_count(settings):
    settings.TRUSTED_PROXY_COUNT = 1
    request = RequestFactory().get(
        "/x", REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR="198.51.100.1, 203.0.113.7"
    )
    # One trusted proxy: its appended entry is the last; the spoofable first one is ignored.
    assert _context_seen_by(request).ip == "203.0.113.7"


def test_ip_falls_back_to_remote_addr_when_forwarded_for_unusable(settings):
    settings.TRUSTED_PROXY_COUNT = 1
    for header in ("", "not-an-ip"):
        request = RequestFactory().get("/x", REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR=header)
        assert _context_seen_by(request).ip == "10.0.0.9"


def test_ip_falls_back_to_remote_addr_when_forwarded_for_is_shorter_than_the_proxy_count(settings):
    """Fewer hops than trusted proxies means the leftmost entry is client-supplied: never use it."""
    settings.TRUSTED_PROXY_COUNT = 2
    request = RequestFactory().get(
        "/x", REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR="198.51.100.66"
    )
    assert _context_seen_by(request).ip == "10.0.0.9"


def test_ip_uses_the_nth_entry_from_the_right_when_the_chain_is_long_enough(settings):
    settings.TRUSTED_PROXY_COUNT = 2
    request = RequestFactory().get(
        "/x",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="198.51.100.66, 203.0.113.7, 10.1.1.1",  # first is client-forged
    )
    assert _context_seen_by(request).ip == "203.0.113.7"


def test_api_error_renders_code_and_status(client):
    body = _assert_problem(client.get("/api/v1/_t/conflict"), 409, "X")
    assert body["detail"] == "already there"


def test_validation_error_has_errors_map(client):
    body = _assert_problem(client.get("/api/v1/_t/invalid"), 400, "VALIDATION_ERROR")
    assert body["errors"] == {"name": ["This field is required."]}


def test_not_authenticated_is_401(client):
    _assert_problem(client.get("/api/v1/_t/unauth"), 401, "UNAUTHENTICATED")


def test_django_permission_denied_is_403(client):
    _assert_problem(client.get("/api/v1/_t/django-forbidden"), 403, "FORBIDDEN")


def test_throttled_is_429_with_retry_after(client):
    response = client.get("/api/v1/_t/slow")
    _assert_problem(response, 429, "THROTTLED")
    assert response["Retry-After"] == "7"


def test_wrong_method_is_405_problem(client):
    _assert_problem(client.post("/api/v1/health", {}), 405, "METHOD_NOT_ALLOWED")


def test_missing_idempotency_key_is_400_problem(client):
    response = client.post("/api/v1/_t/idem", {}, content_type="application/json")
    _assert_problem(response, 400, "IDEMPOTENCY_KEY_REQUIRED")


def test_idempotency_conflict_is_409_problem(client, db):
    def post(payload):
        return client.post(
            "/api/v1/_t/idem",
            payload,
            content_type="application/json",
            headers={"Idempotency-Key": "k1"},
        )

    assert post({"a": 1}).status_code == 201
    _assert_problem(post({"a": 2}), 409, "IDEMPOTENCY_KEY_REUSED")


def test_a_view_declaring_no_permissions_denies_anonymous_requests(client, db):
    """Secure default: DRF's AllowAny fallback is replaced by IsAuthenticated (settings)."""
    _assert_problem(client.get("/api/v1/_t/undeclared"), 401, "UNAUTHENTICATED")


def test_public_endpoints_stay_public_under_the_secure_default(client, db):
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/schema/").status_code == 200
    _assert_problem(client.get("/api/v1/does-not-exist"), 404, "NOT_FOUND")
    refresh = client.post("/api/v1/auth/refresh", {}, content_type="application/json")
    assert refresh.status_code == 400


def test_role_permission_denies_customer_with_403(client):
    response = client.get("/api/v1/_t/admin-only", headers={"X-Test-Role": "customer"})
    _assert_problem(response, 403, "FORBIDDEN")


def test_role_permission_allows_matching_role(client):
    response = client.get("/api/v1/_t/admin-only", headers={"X-Test-Role": "admin"})
    assert response.status_code == 200


def test_role_permission_without_actor_is_401_over_http(client):
    _assert_problem(client.get("/api/v1/_t/no-actor"), 401, "UNAUTHENTICATED")


def test_role_permission_without_actor_raises_not_authenticated():
    permission = RolePermission.for_roles("admin")()
    with pytest.raises(NotAuthenticated):
        permission.has_permission(SimpleNamespace(), view=None)


def test_role_permission_with_fake_request_and_actor():
    permission = RolePermission.for_roles("admin", "manager")()

    def request_with(*roles):
        actor = Actor(user_id=uuid.uuid4(), roles=frozenset(roles), store_ids=frozenset())
        return SimpleNamespace(actor=actor)

    assert permission.has_permission(request_with("manager"), view=None) is True
    assert permission.has_permission(request_with("customer"), view=None) is False


def test_role_permission_without_roles_denies_everyone():
    actor = Actor(user_id=uuid.uuid4(), roles=frozenset({"admin"}), store_ids=frozenset())
    assert RolePermission().has_permission(SimpleNamespace(actor=actor), view=None) is False


def test_page_size_is_capped_at_100(client, db):
    Widget.objects.bulk_create([Widget(name=f"w{i}") for i in range(105)])
    body = client.get("/api/v1/_t/widgets?page_size=1000").json()
    assert len(body["results"]) == 100
    assert body["next"]


def test_default_page_size_is_25_and_page_size_param_honoured(client, db):
    Widget.objects.bulk_create([Widget(name=f"w{i}") for i in range(30)])
    assert len(client.get("/api/v1/_t/widgets").json()["results"]) == 25
    assert len(client.get("/api/v1/_t/widgets?page_size=2").json()["results"]) == 2


def test_pagination_class_settings():
    paginator = DefaultCursorPagination()
    assert (paginator.page_size, paginator.max_page_size) == (25, 100)
    assert paginator.page_size_query_param == "page_size"


def test_api_error_extra_is_merged_into_problem_body(client):
    body = _assert_problem(client.get("/api/v1/_t/conflict-extra"), 409, "X_EXTRA")
    assert body["variant_ids"] == ["a", "b"]


def test_django_validation_error_maps_to_400_validation_error():
    from django.core.exceptions import ValidationError

    from apps.kernel.api.exceptions import _classify

    code, status, _, extra = _classify(ValidationError({"name": ["bad"]}))
    assert (code, status, extra) == ("VALIDATION_ERROR", 400, {"errors": {"name": ["bad"]}})
    code, status, _, extra = _classify(ValidationError("nope"))
    assert (code, status, extra) == (
        "VALIDATION_ERROR",
        400,
        {"errors": {"non_field_errors": ["nope"]}},
    )
