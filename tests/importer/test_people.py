import json

import pytest
from django.core.management import call_command

from apps.importer import ecom_dump, people
from apps.importer.models import ArchivedOrder, ImportMapping
from apps.wallet import contracts as wallet
from tests.importer.fixtures import row

pytestmark = pytest.mark.django_db


def dump():
    """Synthetic data only."""
    return [
        row("users.user", 1, mobile="01710000001", email="a@example.test"),
        row("users.user", 2, mobile="01710000002", email="a@example.test"),  # email clash
        row("users.user", 3, mobile="bad"),
        row("orders.order", 10, user=1, number="OLD-1", status="delivered", total="500.00"),
        row("wallet.wallet", 1, user=1, balance="150.00"),  # reconciles
        row("wallet.wallet", 2, user=2, balance="99.00"),  # does not
        row("wallet.wallet", 3, user=9, balance="5.00"),  # unknown customer
        row("wallet.transaction", 1, wallet=1, kind="credit", amount="200.00"),
        row("wallet.transaction", 2, wallet=1, kind="debit", amount="50.00"),
        row("wallet.transaction", 3, wallet=2, kind="credit", amount="10.00"),
        row("users.user", 4, mobile="01710000004", email="d@example.test"),
    ]


def test_dry_run_writes_nothing():
    r = people.run_people_import(dump())
    assert not r.applied and r.to_create["customers"] == 4 and r.to_create["opening_balances"] == 1
    assert ImportMapping.objects.count() == 0 and ArchivedOrder.objects.count() == 0


def test_apply_reconciles_is_idempotent_and_passwordless():
    r = people.run_people_import(dump(), apply=True)
    assert r.problems["invalid_mobile"] == [{"user": "3"}]
    assert [p["wallet"] for p in r.problems["wallet_unreconciled"]] == ["2"]
    assert [p["wallet"] for p in r.problems["wallet_without_customer"]] == ["3"]
    uid = ImportMapping.objects.get(source="ecom-main", source_pk="1", target_type="customer")
    assert str(wallet.balance(uid.target_id).balance) == "150.00"
    from apps.identity.models import User

    assert not User.objects.get(pk=uid.target_id).has_usable_password()
    assert ArchivedOrder.objects.get().user_id == uid.target_id
    again = people.run_people_import(dump(), apply=True)
    assert again.to_create["customers"] == 0 and again.to_create["opening_balances"] == 0
    assert str(wallet.balance(uid.target_id).balance) == "150.00"


def test_command_dry_run_by_default(tmp_path):
    path = tmp_path / "d.json"
    path.write_text(json.dumps(dump()))
    call_command("import_people", str(path))
    assert ImportMapping.objects.count() == 0
    assert list(ecom_dump.iter_objects(path))
