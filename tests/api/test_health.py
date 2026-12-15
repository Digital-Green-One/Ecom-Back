import pytest

pytestmark = pytest.mark.db


def test_health_ok(client, db):
    r = client.get("/api/v1/health")
    assert r.status_code == 200 and r.json() == {"status": "ok", "db": "ok"}


def test_health_degraded_when_db_down(client, monkeypatch):
    monkeypatch.setattr("apps.kernel.api.health.check_db", lambda: False)
    r = client.get("/api/v1/health")
    assert r.status_code == 503 and r.json()["db"] == "error"
