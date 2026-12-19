import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.identity import contracts, seeds
from apps.identity.models import User
from apps.kernel.context import reset_context

pytestmark = [pytest.mark.db, pytest.mark.django_db]


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


@pytest.fixture
def debug_on(settings):
    settings.DEBUG = True


def run(*args):
    call_command("seed_dev_data", "--core", *args, stdout=_Sink())


class _Sink:
    def write(self, *_):
        pass

    def flush(self):
        pass


def test_refuses_to_run_without_debug(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        run()
    assert User.objects.count() == 0


def test_creates_one_staff_user_per_role_and_two_customers(debug_on):
    run()
    assert User.objects.count() == len(seeds.SEED_USERS) == 8
    for seed in seeds.SEED_USERS:
        user = User.objects.get(mobile=f"+88{seed.mobile}")
        actor = contracts.get_actor(user.id)
        assert actor.roles == {seed.role}, seed
        assert user.kind == ("customer" if seed.role == "customer" else "staff")


def test_is_idempotent_and_leaves_existing_users_untouched(debug_on):
    run()
    admin = User.objects.get(mobile="+8801700000001")
    password_hash = admin.password
    run("--password", "Another-Pass-999")
    assert User.objects.count() == 8
    admin.refresh_from_db()
    assert admin.password == password_hash  # not re-hashed / not overwritten


def test_custom_password_applies_to_new_users(debug_on):
    run("--password", "My-Own-Pass-4321")
    user = User.objects.get(mobile="+8801711000001")
    assert user.check_password("My-Own-Pass-4321")
    assert not user.check_password(seeds.DEFAULT_PASSWORD)


def test_seeded_users_can_log_in(debug_on, client):
    run()
    for mobile in ("01700000001", "+8801711000002"):
        r = client.post(
            "/api/v1/auth/login",
            {"mobile": mobile, "password": seeds.DEFAULT_PASSWORD},
            content_type="application/json",
        )
        assert r.status_code == 200, r.content
        assert {"access", "refresh", "expires_in"} <= set(r.json())


def test_warehouse_and_cashier_are_scoped_to_the_seeded_stores(debug_on):
    run()
    run()  # idempotent
    wh = contracts.get_actor(User.objects.get(mobile="+8801700000005").id)
    cashier = contracts.get_actor(User.objects.get(mobile="+8801700000006").id)
    assert len(wh.store_ids) == 2
    assert len(cashier.store_ids) == 1
    assert (
        contracts.get_actor(User.objects.get(mobile="+8801700000001").id).store_ids == frozenset()
    )
