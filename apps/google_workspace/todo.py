"""Google Tasks (`tasks` scope)."""

from datetime import date
from uuid import UUID

from apps.google_workspace import client as gclient
from apps.google_workspace import connection as conn_svc

BASE = gclient.TASKS


def _conn(user_id: UUID):
    return conn_svc.require_feature(user_id, "tasks")


def _task(raw: dict) -> dict:
    return {
        "id": raw.get("id", ""),
        "title": raw.get("title", ""),
        "notes": raw.get("notes", ""),
        "status": raw.get("status", "needsAction"),
        "due": (raw.get("due") or "")[:10],
        "completed_at": raw.get("completed", ""),
        "updated": raw.get("updated", ""),
    }


def list_task_lists(user_id: UUID) -> list[dict]:
    conn = _conn(user_id)
    data = conn_svc.call(conn, "GET", f"{BASE}/users/@me/lists", params={"maxResults": 100})
    lists = [{"id": i.get("id", ""), "title": i.get("title", "")} for i in data.get("items", [])]
    conn_svc.audit_action(
        "google.tasks.lists", "google_connection", str(conn.pk), {"count": len(lists)}
    )
    return lists


def list_tasks(user_id: UUID, list_id: str, show_completed: bool = False) -> list[dict]:
    conn = _conn(user_id)
    lid = conn_svc.safe_id(list_id, "task list id")
    data = conn_svc.call(
        conn,
        "GET",
        f"{BASE}/lists/{lid}/tasks",
        params={
            "maxResults": 100,
            "showCompleted": str(show_completed).lower(),
            "showHidden": "false",
        },
    )
    tasks = [_task(t) for t in data.get("items", [])]
    conn_svc.audit_action("google.tasks.list", "google_task_list", list_id, {"count": len(tasks)})
    return tasks


def create_task(user_id: UUID, list_id: str, title: str, notes: str, due: date | None) -> dict:
    conn = _conn(user_id)
    lid = conn_svc.safe_id(list_id, "task list id")
    body: dict = {"title": title}
    if notes:
        body["notes"] = notes
    if due:
        body["due"] = f"{due.isoformat()}T00:00:00.000Z"
    task = _task(conn_svc.call(conn, "POST", f"{BASE}/lists/{lid}/tasks", body=body))
    conn_svc.audit_action("google.tasks.create", "google_task", task["id"], {"list": list_id})
    return task


def complete_task(user_id: UUID, list_id: str, task_id: str) -> dict:
    conn = _conn(user_id)
    lid = conn_svc.safe_id(list_id, "task list id")
    tid = conn_svc.safe_id(task_id, "task id")
    task = _task(
        conn_svc.call(
            conn, "PATCH", f"{BASE}/lists/{lid}/tasks/{tid}", body={"status": "completed"}
        )
    )
    conn_svc.audit_action("google.tasks.complete", "google_task", task_id, {"list": list_id})
    return task


def delete_task(user_id: UUID, list_id: str, task_id: str) -> None:
    conn = _conn(user_id)
    lid = conn_svc.safe_id(list_id, "task list id")
    tid = conn_svc.safe_id(task_id, "task id")
    conn_svc.call(conn, "DELETE", f"{BASE}/lists/{lid}/tasks/{tid}")
    conn_svc.audit_action("google.tasks.delete", "google_task", task_id, {"list": list_id})
