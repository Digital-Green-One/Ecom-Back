import hashlib

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.identity.phone import normalize_mobile
from apps.kernel.models import BaseModel


class UserManager(BaseUserManager):
    use_in_migrations = True

    def get_by_natural_key(self, mobile: str):
        """Look up by any mobile format; an invalid number is simply "no such user"."""
        try:
            normalized = normalize_mobile(mobile)
        except ValueError as exc:
            raise self.model.DoesNotExist("no user with this mobile number") from exc
        return self.get(mobile=normalized)

    def _create(self, mobile: str, password: str | None, email: str | None, **extra):
        user = self.model(mobile=normalize_mobile(mobile), email=email, **extra)
        user.set_password(password)  # None -> unusable password
        user.save(using=self._db)
        return user

    def create_user(
        self, mobile: str, password: str | None = None, email: str | None = None, **extra
    ):
        extra.setdefault("is_superuser", False)
        return self._create(mobile, password, email, **extra)

    def create_superuser(
        self, mobile: str, password: str | None = None, email: str | None = None, **extra
    ):
        extra.setdefault("kind", User.Kind.STAFF)
        extra["is_superuser"] = True
        return self._create(mobile, password, email, **extra)


class User(BaseModel, AbstractBaseUser, PermissionsMixin):
    """A customer or staff member, identified by a normalised E.164 mobile number.

    `is_active` and `is_staff` are derived properties (from `status` / `kind`) rather than
    columns, so there is a single source of truth. Django's auth backends and admin only read
    them as attributes. The trade-off: `User.objects.filter(is_active=True)` does not work;
    filter on `status` instead.
    """

    class Status(models.TextChoices):
        ACTIVE = "active"
        SUSPENDED = "suspended"

    class Kind(models.TextChoices):
        CUSTOMER = "customer"
        STAFF = "staff"

    mobile = models.CharField(max_length=16, unique=True)  # E.164: "+" and at most 15 digits
    email = models.EmailField(null=True, blank=True, unique=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.CUSTOMER)
    locale = models.CharField(max_length=8, default="en")
    name = models.CharField(max_length=120, blank=True, default="")
    # Set when the customer proves control of `email` (verification link or password-reset link);
    # cleared whenever the email changes.
    email_verified_at = models.DateTimeField(null=True, blank=True)

    USERNAME_FIELD = "mobile"
    REQUIRED_FIELDS: list[str] = []

    objects = UserManager()

    @property
    def is_active(self) -> bool:  # type: ignore[override]
        return self.status == self.Status.ACTIVE

    @property
    def is_staff(self) -> bool:
        return self.kind == self.Kind.STAFF

    def save(self, *args, **kwargs):
        # Blank email must be NULL, not "": the unique index would otherwise allow only one.
        self.email = (self.email or "").strip().lower() or None
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.mobile


class Role(BaseModel):
    name = models.CharField(max_length=32, unique=True)

    def __str__(self) -> str:
        return self.name


class StaffScope(BaseModel):
    """Grants `role` to `user` for `store_ids` while `valid_from <= now < valid_to`.

    `valid_to` null means open-ended. `store_ids` is a JSON list of UUID strings.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="staff_scopes")
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="+")
    store_ids = models.JSONField(default=list)
    valid_from = models.DateTimeField(default=timezone.now)
    valid_to = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "valid_from"], name="identity_scope_user_idx")]

    def __str__(self) -> str:
        return f"{self.user_id} {self.role_id}"


class LoginEvent(models.Model):
    """One authentication attempt. Written by the auth API (Task 9)."""

    class Outcome(models.TextChoices):
        SUCCESS = "success"
        BAD_CREDENTIALS = "bad_credentials"
        SUSPENDED = "suspended"
        THROTTLED = "throttled"

    user = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    mobile = models.CharField(max_length=32, blank=True)  # as submitted/normalised; may be unknown
    ip = models.CharField(max_length=45, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    outcome = models.CharField(max_length=24, choices=Outcome.choices)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["mobile", "at"], name="identity_login_mobile_idx")]

    def __str__(self) -> str:
        return f"{self.outcome} {self.mobile}"


class RefreshToken(BaseModel):
    """One issued refresh token. Only the sha256 of the raw token is stored.

    Tokens form a *family* (one login session): each rotation issues a successor in the same
    family and stamps `rotated_at` on its predecessor. `revoked_at` ends a token (or, via
    `tokens.revoke_family`, the whole family).
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    family_id = models.UUIDField(db_index=True)
    token_hash = models.CharField(max_length=64, unique=True)  # hex sha256
    expires_at = models.DateTimeField()
    rotated_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    # When the family's first token was issued, copied to every successor so the session age
    # survives purging of old rows. NULL (pre-existing rows) is treated as `created_at`.
    family_started_at = models.DateTimeField(null=True, blank=True)

    @staticmethod
    def hash(raw: str) -> str:
        return hashlib.sha256(raw.encode()).hexdigest()

    def __str__(self) -> str:
        return f"{self.user_id} family={self.family_id}"


class OneTimeToken(BaseModel):
    """A single-use emailed link token (email verification or password reset).

    Only the sha256 of the raw token is stored; the raw value exists in the email only. A token is
    dead once `used_at` is set (consumed, or superseded by a newer token of the same purpose) or
    `expires_at` has passed. For `verify_email` the `email` the link was sent to is recorded, so a
    link cannot verify an address the user has since changed away from.
    """

    class Purpose(models.TextChoices):
        VERIFY_EMAIL = "verify_email"
        RESET_PASSWORD = "reset_password"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    purpose = models.CharField(max_length=24, choices=Purpose.choices)
    token_hash = models.CharField(max_length=64, unique=True)  # hex sha256
    email = models.EmailField(blank=True, default="")
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "purpose", "created_at"], name="identity_ott_idx")]

    @staticmethod
    def hash(raw: str) -> str:
        return hashlib.sha256(raw.encode()).hexdigest()

    def __str__(self) -> str:
        return f"{self.purpose} {self.user_id}"


class Address(BaseModel):
    """A customer's saved delivery address. Orders copy it (snapshot); they never reference it."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="addresses")
    label = models.CharField(max_length=40, blank=True, default="")
    recipient_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20)
    line1 = models.CharField(max_length=200)
    line2 = models.CharField(max_length=200, blank=True, default="")
    city = models.CharField(max_length=80)
    district = models.CharField(max_length=80)
    postal_code = models.CharField(max_length=12, blank=True, default="")
    is_default = models.BooleanField(default=False)

    class Meta:
        ordering = ["-is_default", "-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"], condition=Q(is_default=True), name="identity_address_one_default"
            )
        ]

    def __str__(self) -> str:
        return f"{self.user_id} {self.label or self.line1}"


MEASUREMENT_FIELDS = ("chest", "waist", "hip", "shoulder", "sleeve", "length", "inseam", "neck")
# Sane human ranges per unit (inclusive); the same numbers back the CHECK constraints below.
MEASUREMENT_RANGE = {"cm": (5, 300), "in": (2, 120)}


def _measurement_checks() -> list[models.CheckConstraint]:
    checks = []
    for field in MEASUREMENT_FIELDS:
        in_range = Q(**{f"{field}__isnull": True})
        for unit, (low, high) in MEASUREMENT_RANGE.items():
            in_range |= Q(unit=unit, **{f"{field}__gte": low, f"{field}__lte": high})
        checks.append(
            models.CheckConstraint(condition=in_range, name=f"identity_measurement_{field}_range")
        )
    return checks


class MeasurementProfile(BaseModel):
    """A customer's saved body measurements for custom-fit (tailored) items. Orders copy the
    values (snapshot) when a custom-fit line is placed; they never read this row again."""

    class Unit(models.TextChoices):
        CM = "cm", "Centimetres"
        IN = "in", "Inches"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="measurement_profiles")
    name = models.CharField(max_length=60)
    unit = models.CharField(max_length=2, choices=Unit.choices, default=Unit.CM)
    chest = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    waist = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    hip = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    shoulder = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    sleeve = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    length = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    inseam = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    neck = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    notes = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        ordering = ["name", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["user", "name"], name="identity_measurement_name_uniq"),
            models.CheckConstraint(
                condition=Q(unit__in=["cm", "in"]), name="identity_measurement_unit_valid"
            ),
            *_measurement_checks(),
        ]

    def __str__(self) -> str:
        return f"{self.user_id} {self.name}"
