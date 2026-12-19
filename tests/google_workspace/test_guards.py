"""Structural guards for the module, plus the real HTTP adapter against a patched urlopen
(still no network)."""

import io
import json
import urllib.error
from pathlib import Path

import pytest

from apps.ai_manager import tools
from apps.google_workspace import client as gclient
from apps.google_workspace.api import views

MODULE = Path(__file__).resolve().parents[2] / "apps" / "google_workspace"


def test_ai_manager_gets_no_gmail_or_calendar_tools():
    for name in tools.REGISTRY:
        assert not any(w in name.lower() for w in ("gmail", "mail", "calendar", "google", "task_"))
    ai = Path(tools.__file__).resolve().parent
    for path in ai.rglob("*.py"):
        assert "google_workspace" not in path.read_text(), path


def test_every_google_view_is_staff_only_enabled_gated_and_throttled():
    seen = 0
    from apps.google_workspace.api import urls

    for route in urls.urlpatterns:
        cls = route.callback.view_class
        seen += 1
        names = [p.__name__ for p in cls.permission_classes]
        assert names[0].startswith("RolePermission") and "customer" not in names[0], cls
        assert "GoogleEnabled" in names, cls
        assert issubclass(cls, views.Base), cls
    assert seen >= 17


def test_module_has_no_unsafe_patterns():
    for path in MODULE.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        text = path.read_text()
        assert "dangerouslySetInnerHTML" not in text
        assert "verify=False" not in text and "_create_unverified_context" not in text
        assert "logger.info(" not in text or "token" not in text.split("logger.info(")[1][:80]


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_http_adapter_sends_bearer_json_and_parses(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen.update(
            url=request.full_url,
            auth=request.get_header("Authorization"),
            data=request.data,
            m=request.get_method(),
            timeout=timeout,
        )
        return _Resp(json.dumps({"ok": True}).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    c = gclient.HttpGoogleClient("cid", "sec", 7)
    out = c.call("POST", gclient.CALENDAR + "/x", "tok", params={"a": "1"}, body={"k": "v"})
    assert out == {"ok": True} and seen["url"].endswith("/x?a=1") and seen["auth"] == "Bearer tok"
    assert json.loads(seen["data"]) == {"k": "v"} and seen["m"] == "POST" and seen["timeout"] == 7


def test_http_adapter_errors_carry_status_and_reason_only(monkeypatch):
    def boom(request, timeout):
        body = json.dumps(
            {"error": {"errors": [{"reason": "notFound", "message": "SECRET mail body"}]}}
        )
        raise urllib.error.HTTPError(request.full_url, 404, "nf", {}, io.BytesIO(body.encode()))

    monkeypatch.setattr("urllib.request.urlopen", boom)
    with pytest.raises(gclient.GoogleApiError) as info:
        gclient.HttpGoogleClient("c", "s", 5).call("GET", gclient.GMAIL + "/messages/1", "t")
    assert (info.value.status, info.value.reason) == (404, "notFound") and "SECRET" not in str(
        info.value
    )

    def offline(request, timeout):
        raise urllib.error.URLError("dns")

    monkeypatch.setattr("urllib.request.urlopen", offline)
    with pytest.raises(gclient.GoogleTransportError):
        gclient.HttpGoogleClient("c", "s", 5).call("GET", gclient.GMAIL + "/x", "t")


def test_token_endpoint_invalid_grant_is_an_auth_error(monkeypatch):
    def bad(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 400, "x", {}, io.BytesIO(b'{"error": "invalid_grant"}')
        )

    monkeypatch.setattr("urllib.request.urlopen", bad)
    with pytest.raises(gclient.GoogleAuthError):
        gclient.HttpGoogleClient("c", "s", 5).refresh("rt")

    def good(request, timeout):
        return _Resp(
            json.dumps(
                {"access_token": "a", "expires_in": 10, "refresh_token": "r", "scope": "s"}
            ).encode()
        )

    monkeypatch.setattr("urllib.request.urlopen", good)
    t = gclient.HttpGoogleClient("c", "s", 5).exchange_code("code", "ver", "https://r")
    assert (t.access_token, t.refresh_token, t.expires_in) == ("a", "r", 10)
