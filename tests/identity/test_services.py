import json
import uuid
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.identity import selectors, services
from apps.identity.models import LoginEvent, Role, StaffScope, User
from apps.kernel.context import reset_context
from apps.kernel.errors import ApiError

pytestmark = [pytest.mark.db, pytest.mark.django_db]

E164 = "+8801712345678"
PASSWORD = "correct-horse-battery"


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


def test_auth_user_model_is_identity_user():
    assert get_user_model() is User


def test_roles_are_seeded():
    names = set(Role.objects.values_list("name", flat=True))
    assert names == {"customer", "cashier", "warehouse", "support", "manager", "finance", "admin"}


def test_register_customer_creates_active_customer():
    user = services.register_customer("01712345678", PASSWORD, email="Ana@Example.com")

    user.refresh_from_db()
    assert user.mobile == E164
    assert user.kind == "customer"
    assert user.status == "active"
    assert user.is_active is True
    assert user.locale == "en"
    assert user.email == "ana@example.com"
    assert user.check_password(PASSWORD)
    assert User.USERNAME_FIELD == "mobile"


def test_register_stores_argon2_hash():
    user = services.register_customer("01712345678", PASSWORD)
    assert User.objects.get(pk=user.pk).password.startswith("argon2$")


def test_register_writes_audit_row_without_secrets():
    user = services.register_customer("01712345678", PASSWORD, email="a@example.com")

    row = AuditLog.objects.get(action="identity.user.registered")
    assert (row.entity_type, row.entity_id) == ("user", str(user.id))
    assert row.after == {"id": str(user.id), "mobile": E164, "kind": "customer"}
    assert row.before is None
    dumped = json.dumps(row.after).lower()
    assert "password" not in dumped
    assert PASSWORD not in dumped
    assert user.password not in dumped


@pytest.mark.parametrize(
    "second", ["+8801712345678", "8801712345678", "+880 1712-345678", "০১৭১২৩৪৫৬৭৮"]
)
def test_duplicate_in_any_format_raises_and_creates_one_user(second):
    services.register_customer("01712345678", PASSWORD)

    with pytest.raises(services.MobileAlreadyRegistered) as exc:
        services.register_customer(second, PASSWORD)

    assert isinstance(exc.value, ApiError)
    assert exc.value.status == 409
    assert exc.value.code == "MOBILE_ALREADY_REGISTERED"
    assert User.objects.count() == 1
    assert AuditLog.objects.filter(action="identity.user.registered").count() == 1


def _blind_first_precheck(monkeypatch):
    """Make only the first `mobile_exists` call (the pre-check) miss the existing row."""
    real = selectors.mobile_exists
    calls = []

    def fake(mobile):
        calls.append(mobile)
        return False if len(calls) == 1 else real(mobile)

    monkeypatch.setattr(selectors, "mobile_exists", fake)


def test_race_on_unique_constraint_maps_to_mobile_already_registered(monkeypatch):
    services.register_customer("01712345678", PASSWORD)
    # Simulate losing the race: the pre-check sees nothing, the unique constraint catches it.
    _blind_first_precheck(monkeypatch)

    with pytest.raises(services.MobileAlreadyRegistered):
        services.register_customer("+8801712345678", PASSWORD)

    assert User.objects.count() == 1
    assert AuditLog.objects.filter(action="identity.user.registered").count() == 1


def test_race_does_not_poison_the_outer_transaction(monkeypatch):
    services.register_customer("01712345678", PASSWORD)
    _blind_first_precheck(monkeypatch)

    with transaction.atomic():
        with pytest.raises(services.MobileAlreadyRegistered):
            services.register_customer("01712345678", PASSWORD)
        # the savepoint was rolled back, so the outer transaction is still usable
        assert User.objects.count() == 1


def test_duplicate_email_raises_email_already_registered():
    services.register_customer("01712345678", PASSWORD, email="a@example.com")

    with pytest.raises(services.EmailAlreadyRegistered) as exc:
        services.register_customer("01812345678", PASSWORD, email="A@example.com")

    assert exc.value.status == 409
    assert exc.value.code == "EMAIL_ALREADY_REGISTERED"
    assert User.objects.count() == 1


def test_empty_email_is_stored_as_null_and_not_unique():
    a = services.register_customer("01712345678", PASSWORD, email="")
    b = services.register_customer("01812345678", PASSWORD, email="  ")
    c = services.register_customer("01912345678", PASSWORD)

    for user in (a, b, c):
        user.refresh_from_db()
        assert user.email is None


@pytest.mark.parametrize("raw", ["123", "", "not a number"])
def test_register_with_invalid_mobile_raises_value_error(raw):
    with pytest.raises(ValueError):
        services.register_customer(raw, PASSWORD)
    assert User.objects.count() == 0


@pytest.mark.parametrize("password", ["short1", "1234567890", "password"])
def test_register_rejects_weak_password(password):
    with pytest.raises(ValidationError):
        services.register_customer("01712345678", password)
    assert User.objects.count() == 0
    assert AuditLog.objects.count() == 0


def test_register_rejects_password_shorter_than_eight():
    with pytest.raises(ValidationError) as exc:
        services.register_customer("01712345678", "aZ3!xy")
    assert any(e.code == "password_too_short" for e in exc.value.error_list)


def test_assign_staff_role_creates_scope_marks_staff_and_audits():
    user = services.register_customer("01712345678", PASSWORD)
    store_a, store_b = uuid.uuid4(), uuid.uuid4()

    scope = services.assign_staff_role(user, "cashier", [store_a, store_b])

    scope.refresh_from_db()
    user.refresh_from_db()
    assert user.kind == "staff"
    assert scope.user_id == user.id
    assert scope.role.name == "cashier"
    assert sorted(scope.store_ids) == sorted([str(store_a), str(store_b)])
    assert all(isinstance(s, str) for s in scope.store_ids)
    assert scope.valid_to is None
    row = AuditLog.objects.get(action="identity.staff_scope.assigned")
    assert row.entity_id == str(scope.id)
    assert row.after["user_id"] == str(user.id)
    assert row.after["role"] == "cashier"
    assert "password" not in json.dumps(row.after).lower()


def test_assign_unknown_role_raises_lookup_error_and_changes_nothing():
    user = services.register_customer("01712345678", PASSWORD)

    with pytest.raises(LookupError):
        services.assign_staff_role(user, "wizard", [])

    user.refresh_from_db()
    assert user.kind == "customer"
    assert StaffScope.objects.count() == 0
    assert not AuditLog.objects.filter(action="identity.staff_scope.assigned").exists()


def test_create_superuser_is_staff_and_superuser():
    user = User.objects.create_superuser("01712345678", PASSWORD)
    assert user.mobile == E164
    assert user.is_superuser and user.is_staff
    assert user.kind == "staff"
    assert user.password.startswith("argon2$")


def test_is_active_follows_status():
    user = services.register_customer("01712345678", PASSWORD)
    user.status = "suspended"
    assert user.is_active is False
    user.status = "active"
    assert user.is_active is True


def test_mobile_unique_constraint_exists_in_database():
    services.register_customer("01712345678", PASSWORD)
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create(mobile=E164)


def test_register_issues_bounded_queries():
    with CaptureQueriesContext(connection) as ctx:
        services.register_customer("01712345678", PASSWORD)
    assert len(ctx) < 12


def test_get_by_natural_key_normalises_the_mobile():
    user = services.register_customer("01712345678", PASSWORD)

    assert User.objects.get_by_natural_key("+880 1712-345678").pk == user.pk
    assert User.objects.get_by_natural_key("০১৭১২৩৪৫৬৭৮").pk == user.pk


@pytest.mark.parametrize("raw", ["not-a-number", "", "029876543"])
def test_get_by_natural_key_invalid_mobile_is_does_not_exist(raw):
    with pytest.raises(User.DoesNotExist):
        User.objects.get_by_natural_key(raw)


def test_get_by_natural_key_unknown_mobile_is_does_not_exist():
    with pytest.raises(User.DoesNotExist):
        User.objects.get_by_natural_key("01712345678")


@pytest.mark.parametrize("bad", ["not-a-uuid", "", "123", None])
def test_assign_staff_role_rejects_invalid_store_ids_and_changes_nothing(bad):
    user = services.register_customer("01712345678", PASSWORD)

    with pytest.raises(ValueError):
        services.assign_staff_role(user, "cashier", [uuid.uuid4(), bad])

    user.refresh_from_db()
    assert user.kind == "customer"
    assert not StaffScope.objects.exists()


def test_assign_staff_role_normalises_store_id_strings():
    user = services.register_customer("01712345678", PASSWORD)
    store = uuid.uuid4()

    scope = services.assign_staff_role(user, "cashier", [str(store).upper()])

    assert scope.store_ids == [str(store)]


# --- change_password / suspend_user (Task 10) -------------------------------------------------


def _live_tokens(user):
    from apps.identity.models import RefreshToken

    return RefreshToken.objects.filter(user=user, revoked_at__isnull=True).count()


def test_change_password_sets_hash_revokes_sessions_and_audits():
    from apps.audit.models import AuditLog
    from apps.identity import tokens

    user = services.register_customer("01712345678", PASSWORD)
    tokens.issue_tokens(user)
    tokens.issue_tokens(user)

    services.change_password(user, "another-long-passphrase")

    user.refresh_from_db()
    assert user.check_password("another-long-passphrase")
    assert not user.check_password(PASSWORD)
    assert user.password.startswith("argon2")
    assert _live_tokens(user) == 0
    row = AuditLog.objects.get(action="identity.password_changed")
    assert row.entity_id == str(user.id)
    assert "passphrase" not in json.dumps(row.after or {}) and user.password not in json.dumps(
        row.after or {}
    )


def test_change_password_rejects_weak_password_and_changes_nothing():
    from apps.audit.models import AuditLog
    from apps.identity import tokens

    user = services.register_customer("01712345678", PASSWORD)
    tokens.issue_tokens(user)

    with pytest.raises(ValidationError):
        services.change_password(user, "123")

    user.refresh_from_db()
    assert user.check_password(PASSWORD)
    assert _live_tokens(user) == 1
    assert not AuditLog.objects.filter(action="identity.password_changed").exists()


def test_suspend_user_suspends_revokes_sessions_and_audits():
    from apps.audit.models import AuditLog
    from apps.identity import tokens

    user = services.register_customer("01712345678", PASSWORD)
    tokens.issue_tokens(user)
    tokens.issue_tokens(user)

    services.suspend_user(user)

    user.refresh_from_db()
    assert user.status == "suspended" and user.is_active is False
    assert _live_tokens(user) == 0
    assert AuditLog.objects.filter(
        action="identity.user_suspended", entity_id=str(user.id)
    ).exists()


def test_contracts_expose_change_password_and_suspend_user():
    from apps.identity import contracts, tokens

    user = services.register_customer("01712345678", PASSWORD)
    tokens.issue_tokens(user)
    contracts.change_password(user.id, "another-long-passphrase")
    user.refresh_from_db()
    assert user.check_password("another-long-passphrase")
    contracts.suspend_user(user.id)
    user.refresh_from_db()
    assert user.status == "suspended"
    assert _live_tokens(user) == 0


# --- login lockout --------------------------------------------------------------------------


def _fail(mobile, n, now=None):
    for _ in range(n):
        with pytest.raises(ApiError) as exc:
            services.login(mobile, "wrong-password-1", now=now)
        assert exc.value.code == "INVALID_CREDENTIALS"


def _locked(mobile, password=PASSWORD, now=None):
    with pytest.raises(ApiError) as exc:
        services.login(mobile, password, now=now)
    assert (exc.value.code, exc.value.status) == ("ACCOUNT_LOCKED", 423)
    return exc.value


def test_lockout_after_threshold_even_with_the_correct_password():
    services.register_customer("01712345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD)

    _locked("01712345678")

    last = LoginEvent.objects.order_by("-at", "-id").first()
    assert last.outcome == LoginEvent.Outcome.THROTTLED


def test_locked_login_does_not_verify_the_password_but_burns_comparable_time(monkeypatch):
    user = services.register_customer("01712345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD)
    calls = []
    real = services.check_password
    monkeypatch.setattr(
        services, "check_password", lambda pw, enc: calls.append(enc) or real(pw, enc)
    )
    monkeypatch.setattr(
        User, "check_password", lambda *a, **k: pytest.fail("real password verified")
    )

    _locked("01712345678")

    assert len(calls) == 1 and calls[0] == services._dummy_hash()
    assert user.is_active


def test_lock_expires_after_the_duration():
    services.register_customer("01712345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD)
    later = timezone.now() + services.LOCKOUT_DURATION + timedelta(seconds=1)

    pair = services.login("01712345678", PASSWORD, now=later)

    assert pair.access


def test_still_locked_just_before_the_duration_ends():
    services.register_customer("01712345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD)
    almost = timezone.now() + services.LOCKOUT_DURATION - timedelta(seconds=30)

    _locked("01712345678", now=almost)


def test_attempts_while_locked_do_not_extend_the_lock():
    services.register_customer("01712345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD)
    start = timezone.now()
    for minutes in (5, 10, 14):
        _locked("01712345678", now=start + timedelta(minutes=minutes))

    pair = services.login(
        "01712345678", PASSWORD, now=start + services.LOCKOUT_DURATION + timedelta(seconds=1)
    )

    assert pair.access


def test_failures_after_the_lock_expires_start_a_fresh_count():
    services.register_customer("01712345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD)
    later = timezone.now() + services.LOCKOUT_DURATION + timedelta(minutes=1)

    _fail("01712345678", 1, now=later)

    assert services.login("01712345678", PASSWORD, now=later).access


def test_success_before_the_threshold_resets_the_count():
    services.register_customer("01712345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD - 1)
    services.login("01712345678", PASSWORD)

    _fail("01712345678", services.LOCKOUT_THRESHOLD - 1)

    assert services.login("01712345678", PASSWORD).access


@pytest.mark.parametrize("mobile", ["01999999999", "not a number"])
def test_unknown_and_malformed_mobiles_lock_identically(mobile):
    _fail(mobile, services.LOCKOUT_THRESHOLD)

    err = _locked(mobile)

    assert LoginEvent.objects.latest("id").outcome == LoginEvent.Outcome.THROTTLED
    services.register_customer("01712345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD)
    known = _locked("01712345678")
    assert (err.code, err.status, err.detail) == (known.code, known.status, known.detail)


def test_lock_is_per_mobile():
    services.register_customer("01712345678", PASSWORD)
    services.register_customer("01812345678", PASSWORD)
    _fail("01712345678", services.LOCKOUT_THRESHOLD)

    assert services.login("01812345678", PASSWORD).access
