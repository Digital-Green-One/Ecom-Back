import pytest

from apps.audit.models import AuditLog
from tests.google_workspace.conftest import API, post

pytestmark = pytest.mark.django_db

EVENTS = "/calendars/primary/events"
RANGE = "start=2026-12-21T00:00:00Z&end=2026-12-22T00:00:00Z"


def event(id="e1", start="2026-12-21T10:00:00Z", end="2026-12-21T11:00:00Z", **extra):
    return {
        "id": id,
        "summary": "Standup",
        "start": {"dateTime": start},
        "end": {"dateTime": end},
        **extra,
    }


def test_list_events_in_range(staff, google):
    google.on("GET", EVENTS, {"items": [event(), event("gone", status="cancelled")]})
    r = staff.get(f"{API}/calendar/events?{RANGE}")
    assert r.status_code == 200
    rows = r.json()["results"]
    assert [e["id"] for e in rows] == ["e1"] and rows[0]["all_day"] is False
    params = google.calls[-1][2]
    assert params["singleEvents"] == "true" and params["timeMin"].startswith("2026-12-21")
    assert AuditLog.objects.filter(action="google.calendar.list").exists()


def test_range_is_validated(staff):
    r = staff.get(f"{API}/calendar/events?start=2026-12-22T00:00:00Z&end=2026-12-21T00:00:00Z")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_RANGE"
    r = staff.get(f"{API}/calendar/events?start=2026-01-01T00:00:00Z&end=2026-12-01T00:00:00Z")
    assert r.json()["code"] == "INVALID_RANGE"
    assert staff.get(f"{API}/calendar/events?{RANGE}&junk=1").json()["code"] == "INVALID_FILTER"


NEW = {"summary": "Review", "start": "2026-12-21T10:30:00Z", "end": "2026-12-21T11:30:00Z"}


def test_create_refuses_a_conflict_unless_allowed(staff, google):
    google.on("GET", EVENTS, {"items": [event()]})
    google.on("POST", EVENTS, event("new", summary="Review"))
    r = post(staff, "calendar/events", NEW)
    assert r.status_code == 409 and r.json()["code"] == "CALENDAR_CONFLICT"
    assert r.json()["conflicts"][0]["id"] == "e1" and not google.sent(EVENTS)
    ok = post(staff, "calendar/events", {**NEW, "allow_conflicts": True})
    assert ok.status_code == 201 and ok.json()["id"] == "new"
    assert google.sent(EVENTS)[0][2] == {"sendUpdates": "none"}


def test_create_is_idempotent_and_validates(staff, google):
    google.on("GET", EVENTS, {"items": []})
    google.on("POST", EVENTS, event("new"))
    a = post(staff, "calendar/events", NEW, key="same")
    b = post(staff, "calendar/events", NEW, key="same")
    assert a.status_code == b.status_code == 201 and len(google.sent(EVENTS)) == 1
    assert (
        post(staff, "calendar/events", NEW, key=False).json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    )
    assert post(staff, "calendar/events", {"summary": "x"}).status_code == 400
    r = post(staff, "calendar/events", {**NEW, "attendees": ["a@b.co"], "notify_attendees": True})
    assert r.status_code == 201
    sent = google.sent(EVENTS)[-1]
    assert sent[3]["attendees"] == [{"email": "a@b.co"}] and sent[2] == {"sendUpdates": "all"}


def test_conflict_check_ignores_free_declined_and_excluded(staff, google):
    google.on(
        "GET",
        EVENTS,
        {
            "items": [
                event("busy"),
                event("free", transparency="transparent"),
                event(
                    "no",
                    attendees=[{"email": "me@x.co", "self": True, "responseStatus": "declined"}],
                ),
                event("self"),
                event("later", start="2026-12-21T12:00:00Z", end="2026-12-21T13:00:00Z"),
            ]
        },
    )
    r = staff.get(
        f"{API}/calendar/conflicts?start=2026-12-21T10:00:00Z&end=2026-12-21T11:00:00Z&exclude_event_id=self"
    )
    assert [e["id"] for e in r.json()["results"]] == ["busy"]


def test_update_and_delete(staff, google):
    google.on("PATCH", "/events/e1", event("e1", summary="Moved"))
    google.on("DELETE", "/events/e1", {})
    r = staff.patch(f"{API}/calendar/events/e1", {"summary": "Moved"}, format="json")
    assert r.status_code == 200 and google.calls[-1][3] == {"summary": "Moved"}
    only_start = staff.patch(f"{API}/calendar/events/e1", {"start": NEW["start"]}, format="json")
    assert only_start.json()["code"] == "INVALID_RANGE"
    assert staff.patch(f"{API}/calendar/events/e1", {}, format="json").status_code == 400
    assert staff.delete(f"{API}/calendar/events/e1").status_code == 204
    assert AuditLog.objects.filter(action="google.calendar.delete", entity_id="e1").exists()


def test_event_ids_are_validated_before_use_in_a_url(staff):
    r = staff.patch(f"{API}/calendar/events/a%3Fb%3D1%26x", {"summary": "x"}, format="json")
    assert r.status_code == 400 and r.json()["code"] == "GOOGLE_BAD_ID"


def test_accept_and_decline_patch_only_my_attendee_row(staff, google):
    invite = event(
        "inv",
        attendees=[
            {"email": "boss@x.co", "organizer": True, "responseStatus": "accepted"},
            {"email": "me@x.co", "self": True, "responseStatus": "needsAction"},
        ],
    )
    google.on("GET", "/events/inv", invite)
    google.on("PATCH", "/events/inv", invite)
    r = post(staff, "calendar/events/inv/respond", {"response": "declined"}, key=False)
    assert r.status_code == 200
    patch = google.calls[-1]
    assert patch[3]["attendees"][1]["responseStatus"] == "declined"
    assert patch[3]["attendees"][0]["responseStatus"] == "accepted" and patch[2] == {
        "sendUpdates": "all"
    }
    assert (
        post(staff, "calendar/events/inv/respond", {"response": "maybe"}, key=False).status_code
        == 400
    )
    google.on("GET", "/events/solo", event("solo"))
    r = post(staff, "calendar/events/solo/respond", {"response": "accepted"}, key=False)
    assert r.status_code == 409 and r.json()["code"] == "NOT_AN_ATTENDEE"


# ---- tasks -----------------------------------------------------------------------------------


def test_tasks_lists_create_complete_delete(staff, google):
    google.on("GET", "/users/@me/lists", {"items": [{"id": "L1", "title": "Mine"}]})
    task = {
        "id": "t1",
        "title": "Call supplier",
        "status": "needsAction",
        "due": "2026-12-24T00:00:00.000Z",
    }
    google.on("GET", "/lists/L1/tasks", {"items": [task]})
    google.on("POST", "/lists/L1/tasks", task)
    google.on("PATCH", "/lists/L1/tasks/t1", {**task, "status": "completed"})
    google.on("DELETE", "/lists/L1/tasks/t1", {})
    assert staff.get(f"{API}/tasks/lists").json()["results"] == [{"id": "L1", "title": "Mine"}]
    rows = staff.get(f"{API}/tasks/lists/L1/tasks").json()["results"]
    assert rows[0]["due"] == "2026-12-24" and google.calls[-1][2]["showCompleted"] == "false"
    r = post(staff, "tasks/lists/L1/tasks", {"title": "Call supplier", "due": "2026-12-24"})
    assert r.status_code == 201 and google.sent("/lists/L1/tasks")[0][3]["due"].startswith(
        "2026-12-24T"
    )
    done = staff.post(f"{API}/tasks/lists/L1/tasks/t1/complete")
    assert done.json()["status"] == "completed" and google.calls[-1][3] == {"status": "completed"}
    assert staff.delete(f"{API}/tasks/lists/L1/tasks/t1").status_code == 204
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {"google.tasks.create", "google.tasks.complete", "google.tasks.delete"} <= actions
    assert post(staff, "tasks/lists/L1/tasks", {"title": ""}).status_code == 400
    assert staff.get(f"{API}/tasks/lists/a%3Fb/tasks").json()["code"] == "GOOGLE_BAD_ID"
