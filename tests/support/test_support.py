import pytest

from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/support/tickets"
_k = iter(range(10_000))


def open_ticket(client, **kw):
    body = {"subject": "Late", "message": "Where is it?", **kw}
    r = client.post(API, body, format="json", HTTP_IDEMPOTENCY_KEY=f"k{next(_k)}")
    assert r.status_code == 201, r.content
    return r.json()


def test_customer_scoping_and_internal_notes():
    a, b, staff = client_for("customer"), client_for("customer"), client_for("support")
    t = open_ticket(a)
    url = f"{API}/{t['id']}"
    assert (
        b.get(url).status_code == 404
        and b.post(f"{url}/messages", {"body": "x"}, format="json").status_code == 404
    )
    assert [x["id"] for x in a.get(API).json()["results"]] == [t["id"]] and b.get(API).json()[
        "results"
    ] == []
    staff.post(f"{url}/messages", {"body": "secret", "internal": True}, format="json")
    staff.post(f"{url}/messages", {"body": "We are checking"}, format="json")
    assert [m["body"] for m in a.get(url).json()["messages"]] == ["Where is it?", "We are checking"]
    assert len(staff.get(url).json()["messages"]) == 3
    assert (
        a.post(f"{url}/messages", {"body": "x", "internal": True}, format="json").status_code == 403
    )
    assert len(staff.get(API).json()["results"]) >= 1


def test_workflow_and_reopen_on_reply():
    a, staff = client_for("customer"), client_for("support")
    t = open_ticket(a)
    url = f"{API}/{t['id']}"
    staff.post(f"{url}/messages", {"body": "hi"}, format="json")
    assert a.get(url).json()["status"] == "pending"
    a.post(f"{url}/messages", {"body": "back"}, format="json")
    assert a.get(url).json()["status"] == "open"
    version = a.get(url).json()["version"]
    assert staff.patch(url, {"status": "resolved"}, format="json").status_code == 428
    r = staff.patch(url, {"status": "resolved"}, format="json", HTTP_IF_MATCH=f'"{version}"')
    assert r.status_code == 200 and r.json()["status"] == "resolved"
    stale = staff.patch(url, {"status": "open"}, format="json", HTTP_IF_MATCH=f'"{version}"')
    assert stale.status_code == 412
    a.post(f"{url}/messages", {"body": "still broken"}, format="json")
    assert a.get(url).json()["status"] == "open"
    assert a.post(f"{url}/close").json()["status"] == "closed"
    v = staff.get(url).json()["version"]
    bad = staff.patch(url, {"status": "open"}, format="json", HTTP_IF_MATCH=f'"{v}"')
    assert bad.status_code == 409 and bad.json()["code"] == "INVALID_TICKET_TRANSITION"
    closed = a.post(f"{url}/messages", {"body": "x"}, format="json")
    assert closed.status_code == 409 and closed.json()["code"] == "TICKET_CLOSED"


def test_staff_assign_and_permissions():
    a, staff = client_for("customer"), client_for("support")
    t = open_ticket(a, priority="high")
    url = f"{API}/{t['id']}"
    me = staff.get("/api/v1/me").json().get("id")
    version = staff.get(url).json()["version"]
    assert me
    if me:
        r = staff.patch(url, {"assigned_to": me}, format="json", HTTP_IF_MATCH=f'"{version}"')
        assert r.json()["assigned_to"] == me
        assert len(staff.get(f"{API}?mine=true").json()["results"]) == 1
    assert (
        a.patch(url, {"status": "closed"}, format="json", HTTP_IF_MATCH=f'"{version}"').status_code
        == 403
    )
    assert client_for(None).get(API).status_code == 401
    assert client_for("finance").get(API).status_code == 403
    assert (
        a.post(API, {"subject": "x", "message": "y"}, format="json").status_code == 400
    )  # key required
    assert (
        a.post(
            API,
            {"subject": "x", "message": "y", "order_id": "00000000-0000-4000-8000-000000000000"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="o1",
        ).status_code
        == 404
    )


def test_idempotent_create_replays():
    a = client_for("customer")
    body = {"subject": "S", "message": "M"}
    r1 = a.post(API, body, format="json", HTTP_IDEMPOTENCY_KEY="same")
    r2 = a.post(API, body, format="json", HTTP_IDEMPOTENCY_KEY="same")
    assert r1.json()["id"] == r2.json()["id"] and len(a.get(API).json()["results"]) == 1
