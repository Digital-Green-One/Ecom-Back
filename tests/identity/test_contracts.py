import dataclasses
import uuid
from datetime import timedelta
from uuid import UUID

import pytest
from django.utils import timezone

from kernel.actor import Actor
from modules.identity import contracts, services
from modules.identity.models import Role, StaffScope

pytestmark = [pytest.mark.db, pytest.mark.django_db]

PASSWORD = "correct-horse-battery"


def _staff(mobile="01712345678"):
    user = services.register_customer(mobile, PASSWORD)
    user.kind = "staff"
    user.save(update_fields=["kind"])
    return user


def _scope(user, role, stores, valid_from=None, valid_to=None):
    return StaffScope.objects.create(
        user=user,
        role=Role.objects.get(name=role),
        store_ids=[str(s) for s in stores],
        valid_from=valid_from or timezone.now() - timedelta(days=1),
        valid_to=valid_to,
    )


def test_customer_actor_has_customer_role_and_no_stores():
    user = services.register_customer("01712345678", PASSWORD)

    actor = contracts.get_actor(user.id)

    assert isinstance(actor, Actor)
    assert actor.user_id == user.id
    assert actor.roles == frozenset({"customer"})
    assert actor.store_ids == frozenset()
    assert not actor.is_staff
    with pytest.raises(dataclasses.FrozenInstanceError):
        actor.roles = frozenset()  # type: ignore[misc]


def test_staff_actor_omits_expired_scope():
    user = _staff()
    store = uuid.uuid4()
    old_store = uuid.uuid4()
    now = timezone.now()
    _scope(user, "cashier", [store])
    _scope(
        user,
        "manager",
        [old_store],
        valid_from=now - timedelta(days=10),
        valid_to=now - timedelta(days=1),
    )

    actor = contracts.get_actor(user.id)

    assert actor.roles == frozenset({"cashier"})
    assert actor.store_ids == frozenset({store})
    assert all(isinstance(s, UUID) for s in actor.store_ids)
    assert actor.is_staff


def test_staff_actor_omits_future_scope_and_unions_stores():
    user = _staff()
    s1, s2, s3, future = (uuid.uuid4() for _ in range(4))
    now = timezone.now()
    _scope(user, "cashier", [s1, s2])
    _scope(user, "support", [s2, s3], valid_to=now + timedelta(days=1))
    _scope(user, "admin", [future], valid_from=now + timedelta(days=1))

    actor = contracts.get_actor(user.id)

    assert actor.roles == frozenset({"cashier", "support"})
    assert actor.store_ids == frozenset({s1, s2, s3})


def test_scope_validity_boundaries():
    user = _staff()
    now = timezone.now()
    # valid_to is exclusive: a scope ending exactly now is already expired
    _scope(user, "finance", [], valid_from=now - timedelta(days=1), valid_to=now)
    assert contracts.get_actor(user.id).roles == frozenset()


def test_staff_assigned_via_service_is_visible_in_actor():
    user = services.register_customer("01712345678", PASSWORD)
    store = uuid.uuid4()
    services.assign_staff_role(user, "warehouse", [store])

    actor = contracts.get_actor(user.id)

    assert actor.roles == frozenset({"warehouse"})
    assert actor.store_ids == frozenset({store})


def test_unknown_user_raises_lookup_error():
    with pytest.raises(LookupError):
        contracts.get_actor(uuid.uuid4())


def test_suspended_user_still_returns_actor():
    user = services.register_customer("01712345678", PASSWORD)
    user.status = "suspended"
    user.save(update_fields=["status"])

    assert contracts.get_actor(user.id).roles == frozenset({"customer"})


def test_malformed_stored_store_id_is_skipped_and_logged(caplog):
    user = _staff()
    good = uuid.uuid4()
    _scope(user, "cashier", [good])
    StaffScope.objects.create(
        user=user,
        role=Role.objects.get(name="manager"),
        store_ids=["not-a-uuid", str(good), 42, None],
    )

    with caplog.at_level("WARNING"):
        actor = contracts.get_actor(user.id)

    assert actor.roles == frozenset({"cashier", "manager"})
    assert actor.store_ids == frozenset({good})
    assert "not-a-uuid" in caplog.text


def test_non_list_stored_store_ids_do_not_crash():
    user = _staff()
    StaffScope.objects.create(
        user=user, role=Role.objects.get(name="manager"), store_ids={"oops": 1}
    )

    actor = contracts.get_actor(user.id)

    assert actor.roles == frozenset({"manager"})
    assert actor.store_ids == frozenset()
