import dataclasses
import hashlib
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from apps.audit.models import AuditLog
from apps.identity import services, tokens
from apps.identity.models import RefreshToken
from apps.kernel.context import reset_context
from apps.kernel.errors import ApiError

pytestmark = [pytest.mark.db, pytest.mark.django_db]

PASSWORD = "correct-horse-battery"


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


@pytest.fixture
def user():
    return services.register_customer("01712345678", PASSWORD)


def _assert_invalid(*args, **kwargs):
    with pytest.raises(ApiError) as exc:
        tokens.rotate_refresh(*args, **kwargs)
    assert exc.value.code == "INVALID_REFRESH_TOKEN"
    assert exc.value.status == 401


def _assert_rotated(*args, **kwargs):
    with pytest.raises(ApiError) as exc:
        tokens.rotate_refresh(*args, **kwargs)
    assert exc.value.code == "REFRESH_TOKEN_ROTATED"
    assert exc.value.status == 409


def _row(raw):
    return RefreshToken.objects.get(token_hash=hashlib.sha256(raw.encode()).hexdigest())


def test_constants():
    assert tokens.GRACE_SECONDS == 10


def test_issue_tokens_shape_and_hash_at_rest(user):
    pair = tokens.issue_tokens(user)

    assert dataclasses.is_dataclass(pair)
    assert pair.expires_in == 600
    assert len(pair.refresh) >= 43  # 32 random bytes, url-safe
    row = _row(pair.refresh)
    assert row.token_hash != pair.refresh
    assert pair.refresh not in {
        t for t in RefreshToken.objects.values_list("token_hash", flat=True)
    }
    assert row.user_id == user.id
    assert row.rotated_at is None and row.revoked_at is None
    lifetime = row.expires_at - timezone.now()
    assert timedelta(days=29, hours=23) < lifetime <= timedelta(days=30)


def test_access_token_is_a_10_minute_jwt_with_informational_roles(user):
    pair = tokens.issue_tokens(user)

    access = AccessToken(pair.access)
    assert access["user_id"] == str(user.id)
    assert access["roles"] == ["customer"]
    assert access["exp"] - access["iat"] == 600


def test_new_login_starts_new_family_and_explicit_family_is_kept(user):
    a = tokens.issue_tokens(user)
    b = tokens.issue_tokens(user)
    c = tokens.issue_tokens(user, family_id=_row(a.refresh).family_id)

    assert _row(a.refresh).family_id != _row(b.refresh).family_id
    assert _row(c.refresh).family_id == _row(a.refresh).family_id


def test_rotation_issues_successor_in_same_family_and_marks_predecessor(user):
    r1 = tokens.issue_tokens(user)

    r2 = tokens.rotate_refresh(r1.refresh)

    assert r2.refresh != r1.refresh
    assert r2.access
    first, second = _row(r1.refresh), _row(r2.refresh)
    assert first.rotated_at is not None
    assert first.revoked_at is None
    assert second.family_id == first.family_id
    assert second.rotated_at is None


def test_reuse_within_grace_is_409_rotated_without_revoking_the_family(user):
    r1 = tokens.issue_tokens(user)
    r2 = tokens.rotate_refresh(r1.refresh)

    _assert_rotated(r1.refresh)  # immediately: well inside the grace window
    rotated_at = _row(r1.refresh).rotated_at
    # the boundary is inclusive: exactly GRACE_SECONDS later it is still "rotated elsewhere"
    _assert_rotated(r1.refresh, now=rotated_at + timedelta(seconds=tokens.GRACE_SECONDS))

    assert _row(r2.refresh).revoked_at is None
    r3 = tokens.rotate_refresh(r2.refresh)  # the family is still alive
    assert r3.refresh
    assert not AuditLog.objects.filter(action="identity.refresh_reuse_detected").exists()


def test_reuse_just_after_grace_is_401_and_revokes_the_family(user):
    r1 = tokens.issue_tokens(user)
    tokens.rotate_refresh(r1.refresh)
    rotated_at = _row(r1.refresh).rotated_at

    later = rotated_at + timedelta(seconds=tokens.GRACE_SECONDS, microseconds=1)

    _assert_invalid(r1.refresh, now=later)

    assert not RefreshToken.objects.filter(
        family_id=_row(r1.refresh).family_id, revoked_at__isnull=True
    ).exists()


def test_reuse_after_grace_revokes_the_whole_family_and_audits(user):
    r1 = tokens.issue_tokens(user)
    r2 = tokens.rotate_refresh(r1.refresh)
    later = timezone.now() + timedelta(seconds=tokens.GRACE_SECONDS + 1)

    _assert_invalid(r1.refresh, now=later)

    assert not RefreshToken.objects.filter(
        family_id=_row(r1.refresh).family_id, revoked_at__isnull=True
    ).exists()
    _assert_invalid(r2.refresh)  # the live successor died with the family
    row = AuditLog.objects.get(action="identity.refresh_reuse_detected")
    assert row.entity_type == "user"
    assert row.entity_id == str(user.id)
    assert row.after == {"family_id": str(_row(r1.refresh).family_id)}


def test_reuse_after_grace_leaves_other_families_alone(user):
    other = tokens.issue_tokens(user)
    r1 = tokens.issue_tokens(user)
    tokens.rotate_refresh(r1.refresh)

    _assert_invalid(r1.refresh, now=timezone.now() + timedelta(seconds=30))

    assert tokens.rotate_refresh(other.refresh).refresh


def test_unknown_token_is_invalid(user):
    _assert_invalid("definitely-not-a-token")
    _assert_invalid("")


def test_expired_token_is_invalid(user):
    pair = tokens.issue_tokens(user)

    _assert_invalid(pair.refresh, now=timezone.now() + timedelta(days=31))
    assert _row(pair.refresh).rotated_at is None


def test_revoked_token_is_invalid(user):
    pair = tokens.issue_tokens(user)
    tokens.revoke_family(_row(pair.refresh).family_id)

    _assert_invalid(pair.refresh)
    assert not AuditLog.objects.filter(action="identity.refresh_reuse_detected").exists()


def test_revoke_family_only_touches_that_family_and_is_idempotent(user):
    a = tokens.issue_tokens(user)
    b = tokens.issue_tokens(user)
    family = _row(a.refresh).family_id

    tokens.revoke_family(family)
    first_stamp = _row(a.refresh).revoked_at
    tokens.revoke_family(family)

    assert first_stamp is not None
    assert _row(a.refresh).revoked_at == first_stamp
    assert _row(b.refresh).revoked_at is None
    tokens.revoke_family(uuid.uuid4())  # unknown family: no error


def test_suspended_user_cannot_refresh(user):
    pair = tokens.issue_tokens(user)
    user.status = "suspended"
    user.save(update_fields=["status"])

    _assert_invalid(pair.refresh)


def test_lost_race_does_not_issue_a_second_token(user, monkeypatch):
    """Two simultaneous refreshes both read `rotated_at IS NULL`; only one may win."""
    pair = tokens.issue_tokens(user)
    real_find = tokens._find

    def find_then_lose_race(token_hash):
        token = real_find(token_hash)
        # The competing request commits its rotation between our read and our update.
        RefreshToken.objects.filter(pk=token.pk).update(rotated_at=timezone.now())
        return token

    monkeypatch.setattr(tokens, "_find", find_then_lose_race)
    before = RefreshToken.objects.count()

    _assert_rotated(pair.refresh)  # the loser is told "rotated elsewhere", not "invalid"

    assert RefreshToken.objects.count() == before  # no successor minted by the loser
    assert RefreshToken.objects.filter(revoked_at__isnull=False).count() == 0


def test_lost_race_to_a_revocation_is_plain_invalid(user, monkeypatch):
    """If the competing request was a logout (revoked, not rotated) the answer stays 401."""
    pair = tokens.issue_tokens(user)
    real_find = tokens._find

    def find_then_get_revoked(token_hash):
        token = real_find(token_hash)
        RefreshToken.objects.filter(pk=token.pk).update(revoked_at=timezone.now())
        return token

    monkeypatch.setattr(tokens, "_find", find_then_get_revoked)

    _assert_invalid(pair.refresh)


def test_in_grace_reuse_by_a_suspended_user_is_401_not_rotated(user):
    pair = tokens.issue_tokens(user)
    tokens.rotate_refresh(pair.refresh)
    user.status = "suspended"
    user.save(update_fields=["status"])

    _assert_invalid(pair.refresh)


def test_in_grace_reuse_after_logout_is_401(user):
    pair = tokens.issue_tokens(user)
    successor = tokens.rotate_refresh(pair.refresh)
    services.logout(successor.refresh)

    _assert_invalid(pair.refresh)


# --- session lifetime cap, revoke-all, purge (Task 10) ---------------------------------------


def test_family_max_lifetime_is_ninety_days():
    assert tokens.FAMILY_MAX_LIFETIME == timedelta(days=90)


def test_family_older_than_max_lifetime_is_refused_and_revoked(user):
    pair = tokens.issue_tokens(user)
    row = _row(pair.refresh)
    RefreshToken.objects.filter(pk=row.pk).update(
        family_started_at=timezone.now() - tokens.FAMILY_MAX_LIFETIME - timedelta(minutes=1),
        expires_at=timezone.now() + timedelta(days=5),
    )

    _assert_invalid(pair.refresh)

    assert not RefreshToken.objects.filter(
        family_id=row.family_id, revoked_at__isnull=True
    ).exists()


def test_family_started_at_is_carried_through_every_rotation(user):
    pair = tokens.issue_tokens(user)
    started = _row(pair.refresh).family_started_at
    assert started is not None
    for _ in range(3):
        pair = tokens.rotate_refresh(pair.refresh)
        assert _row(pair.refresh).family_started_at == started


def test_null_family_started_at_falls_back_to_created_at(user):
    pair = tokens.issue_tokens(user)
    RefreshToken.objects.filter(pk=_row(pair.refresh).pk).update(
        family_started_at=None, created_at=timezone.now() - timedelta(days=91)
    )

    _assert_invalid(pair.refresh)


def test_purge_does_not_defeat_the_family_cap(user):
    from apps.identity.tasks import purge_refresh_tokens

    now = timezone.now()
    old = tokens.issue_tokens(user)
    family = _row(old.refresh).family_id
    started = now - timedelta(days=91)
    RefreshToken.objects.filter(pk=_row(old.refresh).pk).update(
        created_at=started, expires_at=now - timedelta(days=61), family_started_at=started
    )
    successor = tokens.issue_tokens(user, family_id=family, family_started_at=started)

    assert purge_refresh_tokens() == 1  # the old row is gone

    _assert_invalid(successor.refresh)
    assert not RefreshToken.objects.filter(family_id=family, revoked_at__isnull=True).exists()


def test_family_just_inside_the_cap_still_rotates(user):
    pair = tokens.issue_tokens(user)
    RefreshToken.objects.filter(pk=_row(pair.refresh).pk).update(
        family_started_at=timezone.now() - timedelta(days=89)
    )

    assert tokens.rotate_refresh(pair.refresh).refresh != pair.refresh


def test_revoke_all_for_user_revokes_only_that_users_live_tokens(user):
    other = services.register_customer("01812345678", PASSWORD)
    a = tokens.issue_tokens(user)
    tokens.issue_tokens(user)
    b = tokens.issue_tokens(other)
    already = RefreshToken.objects.filter(user=user).first()
    RefreshToken.objects.filter(pk=already.pk).update(revoked_at=timezone.now())

    assert tokens.revoke_all_for_user(user.id) == 1
    assert tokens.revoke_all_for_user(user.id) == 0
    assert not RefreshToken.objects.filter(user=user, revoked_at__isnull=True).exists()
    assert _row(b.refresh).revoked_at is None
    _assert_invalid(a.refresh)
