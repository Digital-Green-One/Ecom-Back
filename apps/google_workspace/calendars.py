"""Google Calendar on the user's primary calendar (`calendar.events` scope only). Conflict checks
list the events in the range, so no free/busy scope is needed."""

from datetime import date, datetime, timedelta
from uuid import UUID

from apps.google_workspace import client as gclient
from apps.google_workspace import connection as conn_svc
from apps.kernel.errors import ApiError

BASE = f"{gclient.CALENDAR}/calendars/primary/events"
MAX_RANGE = timedelta(days=93)
RESPONSES = ("accepted", "declined", "tentative")


def _conn(user_id: UUID):
    return conn_svc.require_feature(user_id, "calendar")


def _when(raw: dict) -> tuple[str, bool]:
    if "dateTime" in raw:
        return raw["dateTime"], False
    return raw.get("date", ""), True


def _event(raw: dict) -> dict:
    start, all_day = _when(raw.get("start") or {})
    end, _ = _when(raw.get("end") or {})
    attendees = [
        {
            "email": a.get("email", ""),
            "name": a.get("displayName", ""),
            "response_status": a.get("responseStatus", "needsAction"),
            "is_self": bool(a.get("self")),
            "organizer": bool(a.get("organizer")),
        }
        for a in raw.get("attendees") or []
    ]
    mine = next((a for a in attendees if a["is_self"]), None)
    return {
        "id": raw.get("id", ""),
        "summary": raw.get("summary", ""),
        "description": raw.get("description", ""),
        "location": raw.get("location", ""),
        "start": start,
        "end": end,
        "all_day": all_day,
        "status": raw.get("status", "confirmed"),
        "busy": raw.get("transparency", "opaque") != "transparent",
        "html_link": raw.get("htmlLink", ""),
        "organizer_email": (raw.get("organizer") or {}).get("email", ""),
        "attendees": attendees,
        "my_response": mine["response_status"] if mine else "",
    }


def _check_range(start: datetime, end: datetime) -> None:
    if end <= start:
        raise ApiError("INVALID_RANGE", 400, "end must be after start.")
    if end - start > MAX_RANGE:
        raise ApiError("INVALID_RANGE", 400, "The range may span at most 93 days.")


def _list(conn, start: datetime, end: datetime, limit: int = 250) -> list[dict]:
    data = conn_svc.call(
        conn,
        "GET",
        BASE,
        params={
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": limit,
        },
    )
    return [_event(e) for e in data.get("items", []) if e.get("status") != "cancelled"]


def list_events(user_id: UUID, start: datetime, end: datetime) -> list[dict]:
    _check_range(start, end)
    conn = _conn(user_id)
    events = _list(conn, start, end)
    conn_svc.audit_action(
        "google.calendar.list", "google_connection", str(conn.pk), {"count": len(events)}
    )
    return events


def _overlaps(event: dict, start: datetime, end: datetime) -> bool:
    if not event["busy"] or event["my_response"] == "declined":
        return False
    if event["all_day"]:
        e_start = datetime.combine(date.fromisoformat(event["start"]), datetime.min.time())
        e_end = datetime.combine(date.fromisoformat(event["end"]), datetime.min.time())
        e_start, e_end = e_start.replace(tzinfo=start.tzinfo), e_end.replace(tzinfo=start.tzinfo)
    else:
        e_start, e_end = (datetime.fromisoformat(event[k]) for k in ("start", "end"))
    return e_start < end and e_end > start


def conflicts(
    user_id: UUID, start: datetime, end: datetime, exclude_event_id: str = ""
) -> list[dict]:
    _check_range(start, end)
    conn = _conn(user_id)
    found = [
        e
        for e in _list(conn, start, end)
        if e["id"] != exclude_event_id and _overlaps(e, start, end)
    ]
    conn_svc.audit_action(
        "google.calendar.conflicts", "google_connection", str(conn.pk), {"count": len(found)}
    )
    return found


def _time_body(start: datetime, end: datetime, all_day: bool) -> dict:
    if all_day:
        s, e = start.date(), end.date()
        if e <= s:
            e = s + timedelta(days=1)
        return {"start": {"date": s.isoformat()}, "end": {"date": e.isoformat()}}
    if start.tzinfo is None or end.tzinfo is None:
        raise ApiError("INVALID_RANGE", 400, "start and end need a time zone offset.")
    return {
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }


def create_event(user_id: UUID, data: dict) -> dict:
    conn = _conn(user_id)
    start, end = data["start"], data["end"]
    _check_range(start, end)
    if not data.get("allow_conflicts"):
        clash = [e for e in _list(conn, start, end) if _overlaps(e, start, end)]
        if clash:
            raise ApiError(
                "CALENDAR_CONFLICT",
                409,
                "That time overlaps another event.",
                extra={"conflicts": clash},
            )
    body = {
        "summary": data["summary"],
        "description": data.get("description", ""),
        "location": data.get("location", ""),
        **_time_body(start, end, data.get("all_day", False)),
    }
    if data.get("attendees"):
        body["attendees"] = [{"email": a} for a in data["attendees"]]
    created = conn_svc.call(
        conn,
        "POST",
        BASE,
        params={"sendUpdates": "all" if data.get("notify_attendees") else "none"},
        body=body,
    )
    event = _event(created)
    conn_svc.audit_action(
        "google.calendar.create",
        "google_calendar_event",
        event["id"],
        {
            "attendees": len(data.get("attendees") or []),
            "notify": bool(data.get("notify_attendees")),
        },
    )
    return event


def update_event(user_id: UUID, event_id: str, data: dict) -> dict:
    conn = _conn(user_id)
    eid = conn_svc.safe_id(event_id, "event id")
    body: dict = {}
    for key in ("summary", "description", "location"):
        if key in data:
            body[key] = data[key]
    if "start" in data or "end" in data:
        if "start" not in data or "end" not in data:
            raise ApiError("INVALID_RANGE", 400, "Send both start and end to move an event.")
        _check_range(data["start"], data["end"])
        body.update(_time_body(data["start"], data["end"], data.get("all_day", False)))
    if "attendees" in data:
        body["attendees"] = [{"email": a} for a in data["attendees"]]
    if not body:
        raise ApiError("VALIDATION_ERROR", 400, "Nothing to update.")
    updated = conn_svc.call(
        conn,
        "PATCH",
        f"{BASE}/{eid}",
        params={"sendUpdates": "all" if data.get("notify_attendees") else "none"},
        body=body,
    )
    conn_svc.audit_action(
        "google.calendar.update", "google_calendar_event", event_id, {"fields": sorted(body)}
    )
    return _event(updated)


def delete_event(user_id: UUID, event_id: str, notify_attendees: bool = False) -> None:
    conn = _conn(user_id)
    eid = conn_svc.safe_id(event_id, "event id")
    conn_svc.call(
        conn,
        "DELETE",
        f"{BASE}/{eid}",
        params={"sendUpdates": "all" if notify_attendees else "none"},
    )
    conn_svc.audit_action("google.calendar.delete", "google_calendar_event", event_id)


def respond(user_id: UUID, event_id: str, response: str, notify_organizer: bool = True) -> dict:
    if response not in RESPONSES:
        raise ApiError("VALIDATION_ERROR", 400, "response must be accepted, declined or tentative.")
    conn = _conn(user_id)
    eid = conn_svc.safe_id(event_id, "event id")
    raw = conn_svc.call(conn, "GET", f"{BASE}/{eid}")
    attendees = raw.get("attendees") or []
    if not any(a.get("self") for a in attendees):
        raise ApiError("NOT_AN_ATTENDEE", 409, "You are not an invited attendee of this event.")
    for a in attendees:
        if a.get("self"):
            a["responseStatus"] = response
    updated = conn_svc.call(
        conn,
        "PATCH",
        f"{BASE}/{eid}",
        params={"sendUpdates": "all" if notify_organizer else "none"},
        body={"attendees": attendees},
    )
    conn_svc.audit_action(
        "google.calendar.respond", "google_calendar_event", event_id, {"response": response}
    )
    return _event(updated)
