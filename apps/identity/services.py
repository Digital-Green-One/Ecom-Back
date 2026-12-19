"""Identity writes. Services own the transaction and write the audit row inside it."""

import functools
from collections.abc import Iterable
from datetime import datetime, timedelta
from uuid import UUID

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.identity import credentials, selectors, tokens
from apps.identity.models import LoginEvent, Role, StaffScope, User
from apps.identity.phone import normalize_mobile
from apps.kernel.context import get_context
from apps.kernel.errors import ApiError
from apps.kernel.outbox import publish_event


class MobileAlreadyRegistered(ApiError):
    def __init__(self) -> None:
        super().__init__(
            "MOBILE_ALREADY_REGISTERED", 409, "This mobile number is already registered."
        )


class EmailAlreadyRegistered(ApiError):
    def __init__(self) -> None:
        super().__init__(
            "EMAIL_ALREADY_REGISTERED", 409, "This email address is already registered."
        )


def register_customer(mobile: str, password: str, email: str | None = None) -> User:
    """Create a customer account and audit it in the same transaction.

    Raises (the API layer / Task 9 serializer maps these to 4xx problem responses):
    - `ValueError` for an invalid or empty mobile number (see `phone.normalize_mobile`);
    - `django.core.exceptions.ValidationError` for a password rejected by Django's validators
      (minimum length 8, common/numeric/similar passwords);
    - `MobileAlreadyRegistered` (409) if the number exists in any format;
    - `EmailAlreadyRegistered` (409) if the email exists.
    The audit payload never contains the password or its hash.
    """
    normalized = normalize_mobile(mobile)
    cleaned_email = (email or "").strip().lower() or None
    validate_password(password, user=User(mobile=normalized, email=cleaned_email))

    with transaction.atomic():
        if selectors.mobile_exists(normalized):
            raise MobileAlreadyRegistered
        try:
            # The savepoint keeps a unique-constraint failure from poisoning the caller's
            # transaction (required on Postgres).
            with transaction.atomic():
                user = User.objects.create_user(normalized, password, email=cleaned_email)
        except IntegrityError as exc:
            # Lost a race, or the email is taken: tell the two apart.
            if selectors.mobile_exists(normalized):
                raise MobileAlreadyRegistered from exc
            if cleaned_email and User.objects.filter(email=cleaned_email).exists():
                raise EmailAlreadyRegistered from exc
            raise
        audit.record(
            "identity.user.registered",
            "user",
            str(user.id),
            after={"id": str(user.id), "mobile": user.mobile, "kind": user.kind},
        )
        if user.email:
            request_email_verification(user)
    return user


def assign_staff_role(user: User, role: str, store_ids: Iterable[UUID]) -> StaffScope:
    """Grant `role` over `store_ids` to `user` (open-ended) and mark the user as staff.

    Raises `ValueError` if any store id is not a valid UUID, `LookupError` if the role does not
    exist. Nothing is written in either case.
    """
    stores = sorted({str(UUID(str(s))) for s in store_ids})
    with transaction.atomic():
        try:
            role_row = Role.objects.get(name=role)
        except Role.DoesNotExist as exc:
            raise LookupError(f"unknown role: {role}") from exc
        before_kind = user.kind
        scope = StaffScope.objects.create(user=user, role=role_row, store_ids=stores)
        if user.kind != User.Kind.STAFF:
            user.kind = User.Kind.STAFF
            user.save(update_fields=["kind", "updated_at"])
        audit.record(
            "identity.staff_scope.assigned",
            "staff_scope",
            str(scope.id),
            after={
                "user_id": str(user.id),
                "role": role_row.name,
                "store_ids": stores,
                "user_kind_before": before_kind,
            },
        )
    return scope


class InvalidCredentials(ApiError):
    """Wrong password, unknown/invalid mobile and suspended user all look exactly like this."""

    def __init__(self) -> None:
        super().__init__("INVALID_CREDENTIALS", 401, "Mobile number or password is incorrect.")


@functools.cache
def _dummy_hash() -> str:
    return make_password("dummy-password-for-timing-equalisation")


LOCKOUT_THRESHOLD = 10
LOCKOUT_DURATION = timedelta(minutes=15)
_FAILED = (LoginEvent.Outcome.BAD_CREDENTIALS, LoginEvent.Outcome.SUSPENDED)


class AccountLocked(ApiError):
    """Too many consecutive failures for this mobile (known or not: same answer either way)."""

    def __init__(self) -> None:
        super().__init__(
            "ACCOUNT_LOCKED", 423, "Too many failed sign-in attempts. Try again later."
        )


def _record_login(
    outcome: str, mobile: str, user: User | None, user_agent: str, at: datetime | None = None
) -> None:
    LoginEvent.objects.create(
        user=user,
        mobile=mobile[:32],
        ip=get_context().ip,
        user_agent=user_agent[:255],
        outcome=outcome,
        at=at or timezone.now(),
    )


def _is_locked(key: str, now: datetime) -> bool:
    """True when the latest `LOCKOUT_THRESHOLD` non-throttled attempts for `key` all failed in a
    chain that reaches `now` (each at most `LOCKOUT_DURATION` after the previous one).

    Counted from `LoginEvent` rows: a success ends the streak, THROTTLED rows are ignored (so
    attempts made while locked neither count nor move the window), and the lock lifts
    `LOCKOUT_DURATION` after the last failed attempt.
    """
    recent = (
        LoginEvent.objects.filter(mobile=key)
        .exclude(outcome=LoginEvent.Outcome.THROTTLED)
        .order_by("-at", "-id")
        .values_list("outcome", "at")[:LOCKOUT_THRESHOLD]
    )
    newer = now
    streak = 0
    for outcome, at in recent:
        if outcome not in _FAILED or newer - at > LOCKOUT_DURATION:
            break
        streak += 1
        newer = at
    return streak >= LOCKOUT_THRESHOLD


def login(
    mobile: str, password: str, user_agent: str = "", now: datetime | None = None
) -> tokens.TokenPair:
    """Verify credentials and open a session (new refresh-token family).

    Every failure raises the same `InvalidCredentials` (401) so callers cannot tell an unknown
    number from a wrong password or a suspended account; the real reason is recorded in a
    `LoginEvent` row (written outside any transaction that the raised error could roll back).
    A password check always runs (against a dummy hash for unknown numbers) to equalise timing.

    After `LOCKOUT_THRESHOLD` consecutive failures for one mobile the attempt is refused with
    `AccountLocked` (423) without verifying the password, for every mobile alike (unknown and
    malformed ones included). The lock key is the normalised mobile, or for malformed input the
    submitted text truncated to 32 characters (exactly what the `LoginEvent` stores).
    """
    now = now or timezone.now()
    try:
        key = normalized = normalize_mobile(mobile)
    except ValueError:
        key, normalized = str(mobile)[:32], None

    if _is_locked(key, now):
        check_password(password, _dummy_hash())  # comparable time; the real hash is never checked
        _record_login(LoginEvent.Outcome.THROTTLED, key, None, user_agent, now)
        raise AccountLocked

    if normalized is None:
        check_password(password, _dummy_hash())
        _record_login(LoginEvent.Outcome.BAD_CREDENTIALS, key, None, user_agent, now)
        raise InvalidCredentials

    user = selectors.get_user_by_mobile(normalized)
    if user is None:
        check_password(password, _dummy_hash())
        _record_login(LoginEvent.Outcome.BAD_CREDENTIALS, normalized, None, user_agent, now)
        raise InvalidCredentials
    if not user.check_password(password):
        _record_login(LoginEvent.Outcome.BAD_CREDENTIALS, normalized, user, user_agent, now)
        raise InvalidCredentials
    if not user.is_active:
        _record_login(LoginEvent.Outcome.SUSPENDED, normalized, user, user_agent, now)
        raise InvalidCredentials

    pair = tokens.issue_tokens(user)
    _record_login(LoginEvent.Outcome.SUCCESS, normalized, user, user_agent, now)
    return pair


def refresh(raw_refresh: str, now: datetime | None = None) -> tokens.TokenPair:
    """Rotate a refresh token (see `tokens.rotate_refresh`)."""
    return tokens.rotate_refresh(raw_refresh, now=now)


def logout(raw_refresh: str) -> None:
    """Revoke the session (token family) the refresh token belongs to.

    Idempotent and silent: an unknown or already-ended token is not an error, so the endpoint
    reveals nothing about which tokens exist.
    """
    family_id = selectors.refresh_family_id(raw_refresh)
    if family_id is not None:
        tokens.revoke_family(family_id)


def change_password(user: User, new_password: str, keep_family: UUID | None = None) -> None:
    """Set a new password and end every session of the user (except the `keep_family` one, if
    given), atomically, then queue the "password changed" security email.

    Raises `django.core.exceptions.ValidationError` if Django's validators reject the password
    (nothing is written). The audit row and the event never contain the password or its hash.
    """
    validate_password(new_password, user=user)
    with transaction.atomic():
        user.set_password(new_password)
        user.save(update_fields=["password", "updated_at"])
        revoked = tokens.revoke_all_for_user(user.id, except_family=keep_family)
        audit.record(
            "identity.password_changed",
            "user",
            str(user.id),
            after={"sessions_revoked": revoked},
        )
        publish_event(
            "identity.password_changed",
            1,
            "user",
            user.id,
            {"user_id": str(user.id), "email": user.email or ""},
        )


def suspend_user(user: User) -> None:
    """Suspend the account and end every session of the user, atomically."""
    with transaction.atomic():
        before = user.status
        user.status = User.Status.SUSPENDED
        user.save(update_fields=["status", "updated_at"])
        revoked = tokens.revoke_all_for_user(user.id)
        audit.record(
            "identity.user_suspended",
            "user",
            str(user.id),
            before={"status": before},
            after={"status": user.status, "sessions_revoked": revoked},
        )


def import_customer(mobile: str, email: str | None = None) -> tuple[User, bool]:
    """Create a customer WITHOUT a usable password (they must use password reset) for the one-time
    importer. Returns `(user, created)`; an existing mobile returns the existing user. Never audits
    credentials."""
    normalized = normalize_mobile(mobile)
    with transaction.atomic():
        existing = User.objects.filter(mobile=normalized).first()
        if existing is not None:
            return existing, False
        cleaned = (email or "").strip().lower() or None
        if cleaned and User.objects.filter(email=cleaned).exists():
            cleaned = None  # keep the account, drop the clashing email (reported by the importer)
        user = User.objects.create_user(normalized, None, email=cleaned)
        user.set_unusable_password()
        user.save(update_fields=["password"])
        audit.record(
            "identity.user.imported",
            "user",
            str(user.id),
            after={"id": str(user.id), "mobile": user.mobile, "kind": user.kind},
        )
    return user, True


def _user_not_found(exc: Exception) -> ApiError:
    return ApiError("USER_NOT_FOUND", 404, "User not found.")


def admin_get_user(user_id: UUID) -> User:
    try:
        return selectors.get_user(user_id)
    except LookupError as exc:
        raise _user_not_found(exc) from None


def reactivate_user(user: User) -> None:
    with transaction.atomic():
        before = user.status
        user.status = User.Status.ACTIVE
        user.save(update_fields=["status", "updated_at"])
        audit.record(
            "identity.user_reactivated",
            "user",
            str(user.id),
            before={"status": before},
            after={"status": user.status},
        )


def admin_suspend(user: User) -> None:
    """Suspend from the admin; staff cannot suspend themselves (checked by the caller)."""
    suspend_user(user)


def revoke_sessions(user: User) -> int:
    with transaction.atomic():
        revoked = tokens.revoke_all_for_user(user.id)
        audit.record(
            "identity.sessions_revoked", "user", str(user.id), after={"sessions_revoked": revoked}
        )
    return revoked


def grant_role(user: User, role: str, store_ids: Iterable) -> StaffScope:
    try:
        return assign_staff_role(user, role, store_ids)
    except LookupError:
        raise ApiError("ROLE_NOT_FOUND", 404, f"Unknown role: {role}.") from None
    except ValueError:
        raise ApiError("VALIDATION_ERROR", 400, "store_ids must be UUIDs.") from None


def end_scope(user: User, scope_id: UUID) -> StaffScope:
    try:
        scope = selectors.get_scope(user.id, scope_id)
    except LookupError:
        raise ApiError("SCOPE_NOT_FOUND", 404, "Role grant not found.") from None
    with transaction.atomic():
        scope.valid_to = timezone.now()
        scope.save(update_fields=["valid_to", "updated_at"])
        audit.record(
            "identity.staff_scope.ended",
            "staff_scope",
            str(scope.id),
            after={"user_id": str(user.id), "role": scope.role.name},
        )
    return scope


# --- email verification, password reset, profile ----------------------------------------------


def _publish(event_type: str, user: User, email: str, token: str) -> None:
    publish_event(
        event_type, 1, "user", user.id, {"user_id": str(user.id), "email": email, "token": token}
    )


def request_email_verification(user: User) -> bool:
    """Email the user a verification link for their current address; False if there is nothing to
    do (no email, already verified, or the hourly cap was hit)."""
    if not user.email or user.email_verified_at is not None:
        return False
    with transaction.atomic():
        raw = credentials.issue(
            user, credentials.Purpose.VERIFY_EMAIL, credentials.VERIFY_TTL, email=user.email
        )
        if raw is None:
            return False
        _publish("identity.email_verification_requested", user, user.email, raw)
    return True


def verify_email(raw_token: str) -> User:
    """Consume a verification link and mark the address verified (only if it is still the one the
    link was sent to). Raises `INVALID_VERIFICATION_TOKEN` (400)."""
    with transaction.atomic():
        row = credentials.consume(raw_token, credentials.Purpose.VERIFY_EMAIL)
        user = User.objects.select_for_update().get(pk=row.user_id)
        if not user.email or user.email != row.email:
            raise credentials.invalid_token(credentials.Purpose.VERIFY_EMAIL)
        if user.email_verified_at is None:
            user.email_verified_at = timezone.now()
            user.save(update_fields=["email_verified_at", "updated_at"])
            audit.record("identity.email_verified", "user", str(user.id), after={})
    return user


def request_password_reset(email: str) -> None:
    """Email a reset link if an active account has this address. Always silent: the caller cannot
    tell whether the address exists (the response is identical)."""
    cleaned = (email or "").strip().lower()
    user = (
        User.objects.filter(email=cleaned, status=User.Status.ACTIVE).first() if cleaned else None
    )
    if user is None:
        return
    with transaction.atomic():
        raw = credentials.issue(user, credentials.Purpose.RESET_PASSWORD, credentials.RESET_TTL)
        if raw is not None:
            _publish("identity.password_reset_requested", user, cleaned, raw)


def reset_password(raw_token: str, new_password: str) -> None:
    """Set a new password from a reset link: single use, ends every session, queues the
    "password changed" email. Raises `INVALID_RESET_TOKEN` (400) / `ValidationError`."""
    with transaction.atomic():
        row = credentials.consume(raw_token, credentials.Purpose.RESET_PASSWORD)
        user = User.objects.select_for_update().get(pk=row.user_id)
        change_password(user, new_password)  # a rejected password rolls the consumption back
        credentials.retire_all(user, credentials.Purpose.RESET_PASSWORD)
        if user.email and user.email_verified_at is None:  # they just proved they own the inbox
            user.email_verified_at = timezone.now()
            user.save(update_fields=["email_verified_at", "updated_at"])


def change_own_password(
    user: User, current_password: str, new_password: str, keep_family: UUID | None
) -> None:
    """Customer-initiated change: needs the current password; other sessions are ended, the
    caller's (`keep_family`) survives. Raises `INVALID_CURRENT_PASSWORD` (400)."""
    if not user.check_password(current_password):
        raise ApiError("INVALID_CURRENT_PASSWORD", 400, "The current password is incorrect.")
    change_password(user, new_password, keep_family=keep_family)


_UNSET = object()


def update_profile(user: User, name=_UNSET, email=_UNSET, locale=_UNSET) -> User:
    """Update the editable profile fields (mobile is the login id and cannot change here).

    A changed email clears its verification, sends a new link and must not clash with another
    account (`EMAIL_ALREADY_REGISTERED`, 409).
    """
    with transaction.atomic():
        before = {"name": user.name, "email": user.email, "locale": user.locale}
        if name is not _UNSET:
            user.name = name.strip()
        if locale is not _UNSET:
            user.locale = locale
        new_email = before["email"]
        if email is not _UNSET:
            new_email = (email or "").strip().lower() or None
        email_changed = new_email != before["email"]
        if email_changed:
            if new_email and User.objects.filter(email=new_email).exclude(pk=user.pk).exists():
                raise EmailAlreadyRegistered
            user.email = new_email
            user.email_verified_at = None
        try:
            with transaction.atomic():
                user.save()
        except IntegrityError:
            raise EmailAlreadyRegistered from None
        changed = [k for k, v in before.items() if getattr(user, k) != v]
        if changed:
            audit.record(
                "identity.profile_updated", "user", str(user.id), after={"fields": changed}
            )
        if email_changed and user.email:
            request_email_verification(user)
    return user
