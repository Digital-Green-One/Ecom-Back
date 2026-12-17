import pytest

from apps.audit.models import AuditLog
from apps.identity import services
from apps.identity.models import RefreshToken
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/admin"


def test_user_admin_is_admin_only_and_filterable():
    for role in ("manager", "customer"):
        assert client_for(role).get(f"{API}/users").status_code == 403
    assert client_for(None).get(f"{API}/users").status_code == 401
    admin = client_for("admin")
    target = services.register_customer("01799990001", "correct-horse-battery", "t@x.co")
    rows = admin.get(f"{API}/users", {"search": "t@x.co"}).json()["results"]
    assert [r["id"] for r in rows] == [str(target.id)] and rows[0]["roles"] == []
    staff = admin.get(f"{API}/users", {"kind": "staff"}).json()["results"]
    assert staff and all(r["kind"] == "staff" and r["roles"] for r in staff)
    assert admin.get(f"{API}/users", {"nope": 1}).json()["code"] == "INVALID_FILTER"


def test_grant_end_suspend_reactivate_revoke_are_audited():
    admin = client_for("admin")
    user = services.register_customer("01799990002", "correct-horse-battery")
    url = f"{API}/users/{user.id}"
    store = "7f0c1b1e-0000-4000-8000-000000000001"
    granted = admin.post(
        f"{url}/scopes", {"role": "warehouse", "store_ids": [store]}, format="json"
    ).json()
    assert granted["kind"] == "staff" and granted["roles"] == ["warehouse"]
    assert granted["scopes"][0]["store_ids"] == [store]
    assert admin.post(f"{url}/scopes", {"role": "root"}, format="json").status_code == 400
    ended = admin.post(f"{url}/scopes/{granted['scopes'][0]['id']}/end").json()
    assert ended["roles"] == [] and ended["scopes"][0]["valid_to"]
    assert admin.post(f"{url}/scopes/{granted['scopes'][0]['id'][:-1]}0/end").status_code == 404

    from apps.identity import tokens

    tokens.issue_tokens(user)
    assert admin.get(url).json()["active_sessions"] == 1
    out = admin.post(f"{url}/revoke-sessions").json()
    assert out["sessions_revoked"] == 1
    assert not RefreshToken.objects.filter(user=user, revoked_at__isnull=True).exists()

    assert admin.post(f"{url}/suspend").json()["status"] == "suspended"
    assert admin.post(f"{url}/reactivate").json()["status"] == "active"
    assert admin.post(f"{API}/users/{store}/suspend").json()["code"] == "USER_NOT_FOUND"
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {
        "identity.staff_scope.assigned",
        "identity.staff_scope.ended",
        "identity.sessions_revoked",
        "identity.user_suspended",
        "identity.user_reactivated",
    } <= actions


def test_admin_cannot_suspend_self():
    from rest_framework.test import APIClient
    from rest_framework_simplejwt.tokens import AccessToken

    me = services.register_customer("01799990003", "correct-horse-battery")
    services.assign_staff_role(me, "admin", [])
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(me)}")
    r = c.post(f"{API}/users/{me.id}/suspend")
    assert r.status_code == 409 and r.json()["code"] == "CANNOT_SUSPEND_SELF"


def test_audit_log_viewer_admin_only_with_filters():
    admin = client_for("admin")
    user = services.register_customer("01799990004", "correct-horse-battery")
    assert client_for("manager").get(f"{API}/audit").status_code == 403
    r = admin.get(f"{API}/audit", {"entity_type": "user", "entity_id": str(user.id)})
    assert r.status_code == 200
    rows = r.json()["results"]
    assert [x["action"] for x in rows] == ["identity.user.registered"]
    assert admin.get(f"{API}/audit", {"bad": 1}).status_code == 400
