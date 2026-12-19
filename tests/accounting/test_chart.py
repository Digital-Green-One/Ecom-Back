import uuid
from datetime import date

import pytest
from django.db import connection

from apps.accounting import chart, services
from apps.accounting.models import Account
from apps.kernel.errors import ApiError
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/accounting/accounts"


def mk(code, type_="asset", **kw):
    return chart.create_account(None, code, f"A{code}", type_, **kw)


def test_seeded_codes_have_roles_and_sides():
    cash = Account.objects.get(code="1010")
    assert (cash.system_role, cash.normal_side) == ("cash", "debit")
    assert Account.objects.get(code="2300").system_role == "wallet_liability"
    assert Account.objects.get(code="4000").normal_side == "credit"
    assert chart.account_for_role("card_clearing").code == "1020"  # fallback to gateway clearing


def test_tree_rules():
    hdr = mk("1500", is_postable=False)
    kid = mk("1510", parent_id=hdr.pk)
    assert chart.depth_of(kid) == 2
    with pytest.raises(ApiError) as e:
        mk("1520", parent_id=kid.pk)  # leaf cannot be a parent
    assert e.value.code == "PARENT_NOT_HEADER"
    with pytest.raises(ApiError) as e:
        mk("2500", "liability", parent_id=hdr.pk)
    assert e.value.code == "ACCOUNT_TYPE_MISMATCH"
    with pytest.raises(ApiError) as e:  # cycle: header under its own descendant
        h2 = mk("1600", is_postable=False, parent_id=hdr.pk)
        chart.update_account(None, hdr, hdr.version, {"parent_id": h2.pk})
    assert e.value.code == "ACCOUNT_CYCLE"


def test_depth_limit():
    parent = None
    for i in range(chart.MAX_DEPTH):
        parent = mk(f"16{i}0", is_postable=False, parent_id=parent.pk if parent else None)
    with pytest.raises(ApiError) as e:
        mk("1699", parent_id=parent.pk)
    assert e.value.code == "ACCOUNT_TOO_DEEP"


def test_only_leaf_accounts_take_lines_and_type_is_locked_once_posted():
    hdr = mk("1500", is_postable=False)
    with pytest.raises(ApiError) as e:
        services.post_entry([("1500", 5, 0), ("4000", 0, 5)], "x", "k1", date(2026, 12, 1))
    assert e.value.code == "ACCOUNT_NOT_POSTABLE"
    cash = Account.objects.get(code="1010")
    services.post_entry([("1010", 5, 0), ("4000", 0, 5)], "x", "k2", date(2026, 12, 1))
    for changes, code in (
        ({"type": "expense"}, "ACCOUNT_HAS_LINES"),
        ({"is_postable": False}, "ACCOUNT_HAS_LINES"),
        ({"active": False}, "ACCOUNT_IN_USE_BY_ROLE"),
        ({"system_role": "vat_payable", "is_postable": True}, None),
    ):
        if code:
            with pytest.raises(ApiError) as e:
                chart.update_account(None, cash, cash.version, changes)
            assert e.value.code == code
    assert hdr.pk


def test_role_unique_and_validated():
    with pytest.raises(ApiError) as e:
        mk("1700", system_role="cash")
    assert e.value.code == "SYSTEM_ROLE_TAKEN"
    with pytest.raises(ApiError) as e:
        mk("1701", system_role="bogus")
    assert e.value.code == "INVALID_SYSTEM_ROLE"


def test_api_create_edit_deactivate():
    c = client_for("finance")
    r = c.post(
        API,
        {"code": "1800", "name": "Fixed assets", "type": "asset", "is_postable": False},
        format="json",
    )
    assert r.status_code == 201, r.content
    hid = r.json()["id"]
    k = c.post(
        API, {"code": "1810", "name": "Vans", "type": "asset", "parent_id": hid}, format="json"
    )
    assert k.status_code == 201 and k.json()["normal_side"] == "debit"
    kid = k.json()
    assert c.patch(f"{API}/{hid}", {"active": False}, format="json").status_code == 428
    bad = c.patch(f"{API}/{hid}", {"active": False}, format="json", HTTP_IF_MATCH='"1"')
    assert bad.json()["code"] == "ACCOUNT_HAS_ACTIVE_CHILDREN"
    ok = c.patch(
        f"{API}/{kid['id']}",
        {"active": False, "name": "Vehicles"},
        format="json",
        HTTP_IF_MATCH='"1"',
    )
    assert ok.status_code == 200 and ok.json()["active"] is False and ok.json()["version"] == 2
    ty = c.patch(f"{API}/{kid['id']}", {"type": "expense"}, format="json", HTTP_IF_MATCH='"2"')
    assert ty.json()["code"] == "ACCOUNT_TYPE_MISMATCH"
    assert (
        c.patch(f"{API}/{uuid.uuid4()}", {}, format="json", HTTP_IF_MATCH='"1"').status_code == 404
    )
    assert (
        client_for("manager")
        .patch(f"{API}/{hid}", {}, format="json", HTTP_IF_MATCH='"1"')
        .status_code
        == 403
    )


def test_append_only_triggers_still_installed():
    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM sqlite_master "
            "WHERE type='trigger' AND name LIKE 'accounting_journal%'"
        )
        assert cur.fetchone()[0] == 4
