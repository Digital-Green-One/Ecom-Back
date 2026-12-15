import uuid

import pytest

from apps.kernel.actor import Actor

pytestmark = pytest.mark.unit


def make(*roles: str) -> Actor:
    return Actor(user_id=uuid.uuid4(), roles=frozenset(roles), store_ids=frozenset())


def test_has_role_matches_any_given_name():
    actor = make("cashier")
    assert actor.has_role("manager", "cashier")
    assert not actor.has_role("manager", "admin")


def test_is_staff_is_any_role_other_than_customer():
    assert not make("customer").is_staff
    assert not make().is_staff
    assert make("cashier").is_staff
    assert make("customer", "manager").is_staff


def test_actor_is_frozen():
    actor = make("customer")
    with pytest.raises(AttributeError):
        actor.roles = frozenset()  # type: ignore[misc]
