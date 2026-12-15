"""Identity writes. Services own the transaction and write the audit row inside it."""

from collections.abc import Iterable
from uuid import UUID

from django.contrib.auth.password_validation import validate_password
from django.db import IntegrityError, transaction

from kernel.errors import ApiError
from modules.audit import contracts as audit
from modules.identity import selectors
from modules.identity.models import Role, StaffScope, User
from modules.identity.phone import normalize_mobile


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
