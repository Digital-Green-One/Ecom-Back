"""Identity writes. Services own the transaction and write the audit row inside it."""

import functools
from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.db import IntegrityError, transaction

from apps.audit import contracts as audit
from apps.identity import selectors, tokens
from apps.identity.models import LoginEvent, Role, StaffScope, User
from apps.identity.phone import normalize_mobile
from apps.kernel.context import get_context
from apps.kernel.errors import ApiError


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


def _record_login(outcome: str, mobile: str, user: User | None, user_agent: str) -> None:
    LoginEvent.objects.create(
        user=user,
        mobile=mobile[:32],
        ip=get_context().ip,
        user_agent=user_agent[:255],
        outcome=outcome,
    )


def login(mobile: str, password: str, user_agent: str = "") -> tokens.TokenPair:
    """Verify credentials and open a session (new refresh-token family).

    Every failure raises the same `InvalidCredentials` (401) so callers cannot tell an unknown
    number from a wrong password or a suspended account; the real reason is recorded in a
    `LoginEvent` row (written outside any transaction that the raised error could roll back).
    A password check always runs (against a dummy hash for unknown numbers) to equalise timing.
    """
    try:
        normalized = normalize_mobile(mobile)
    except ValueError:
        check_password(password, _dummy_hash())
        _record_login(LoginEvent.Outcome.BAD_CREDENTIALS, str(mobile), None, user_agent)
        raise InvalidCredentials from None

    user = selectors.get_user_by_mobile(normalized)
    if user is None:
        check_password(password, _dummy_hash())
        _record_login(LoginEvent.Outcome.BAD_CREDENTIALS, normalized, None, user_agent)
        raise InvalidCredentials
    if not user.check_password(password):
        _record_login(LoginEvent.Outcome.BAD_CREDENTIALS, normalized, user, user_agent)
        raise InvalidCredentials
    if not user.is_active:
        _record_login(LoginEvent.Outcome.SUSPENDED, normalized, user, user_agent)
        raise InvalidCredentials

    pair = tokens.issue_tokens(user)
    _record_login(LoginEvent.Outcome.SUCCESS, normalized, user, user_agent)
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


def change_password(user: User, new_password: str) -> None:
    """Set a new password and end every session of the user, atomically.

    Raises `django.core.exceptions.ValidationError` if Django's validators reject the password
    (nothing is written). The audit row never contains the password or its hash.
    """
    validate_password(new_password, user=user)
    with transaction.atomic():
        user.set_password(new_password)
        user.save(update_fields=["password", "updated_at"])
        revoked = tokens.revoke_all_for_user(user.id)
        audit.record(
            "identity.password_changed",
            "user",
            str(user.id),
            after={"sessions_revoked": revoked},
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
