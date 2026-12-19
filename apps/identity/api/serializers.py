from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from apps.identity import services
from apps.identity.phone import normalize_mobile

INVALID_MOBILE = "Enter a valid mobile number."


class RegisterSerializer(serializers.Serializer):
    mobile = serializers.CharField(max_length=32)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    # 254 = User.email column length (SQLite does not enforce it, Postgres does).
    email = serializers.EmailField(
        required=False, allow_null=True, allow_blank=True, max_length=254
    )

    def validate_mobile(self, value: str) -> str:
        try:
            return normalize_mobile(value)
        except ValueError:
            raise serializers.ValidationError(INVALID_MOBILE) from None

    def validate_password(self, value: str) -> str:
        try:
            validate_password(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(list(exc.messages)) from None
        return value

    def create(self, validated_data):
        try:
            return services.register_customer(
                validated_data["mobile"],
                validated_data["password"],
                email=validated_data.get("email"),
            )
        except ValueError:
            raise serializers.ValidationError({"mobile": [INVALID_MOBILE]}) from None
        except DjangoValidationError as exc:
            # Validators that need the account (e.g. password similar to the mobile/email).
            raise serializers.ValidationError({"password": list(exc.messages)}) from None


class RegisteredUserSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    mobile = serializers.CharField()


class LoginSerializer(serializers.Serializer):
    # The mobile is deliberately not format-validated here: a malformed number must be
    # indistinguishable from a wrong password.
    mobile = serializers.CharField(max_length=64)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)


class RefreshSerializer(serializers.Serializer):
    # Tokens are `secrets.token_urlsafe`: printable ASCII only. Anything else (lone surrogates
    # included) is rejected before it can reach hashing or the database.
    refresh = serializers.RegexField(r"\A[\x21-\x7e]+\Z", max_length=512)


class TokenPairSerializer(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField()
    expires_in = serializers.IntegerField(help_text="Access token lifetime in seconds.")


class MeSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    mobile = serializers.CharField()
    email = serializers.EmailField(allow_null=True)
    kind = serializers.ChoiceField(choices=["customer", "staff"])
    roles = serializers.ListField(child=serializers.CharField())
    store_ids = serializers.ListField(child=serializers.UUIDField())
    locale = serializers.CharField()
    name = serializers.CharField(allow_blank=True)
    email_verified = serializers.BooleanField()


class ProfileUpdateSerializer(serializers.Serializer):
    """PATCH /me: only the fields sent change. The mobile number is the login id (not editable)."""

    name = serializers.CharField(max_length=120, required=False, allow_blank=True)
    email = serializers.EmailField(
        max_length=254, required=False, allow_null=True, allow_blank=True
    )
    locale = serializers.ChoiceField(choices=["en", "bn"], required=False)


def _checked_password(value: str) -> str:
    try:
        validate_password(value)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(list(exc.messages)) from None
    return value


class PasswordChangeSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)

    def validate_new_password(self, value: str) -> str:
        return _checked_password(value)


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


class AcceptedSerializer(serializers.Serializer):
    detail = serializers.CharField()


class LinkTokenSerializer(serializers.Serializer):
    # Tokens are `secrets.token_urlsafe(32)`: printable ASCII only.
    token = serializers.RegexField(r"\A[\x21-\x7e]+\Z", max_length=128)


class ResetPasswordSerializer(LinkTokenSerializer):
    new_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)

    def validate_new_password(self, value: str) -> str:
        return _checked_password(value)


PHONE_RE = r"^\+?[0-9]{7,15}$"


class AddressSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    label = serializers.CharField(max_length=40, required=False, allow_blank=True)
    recipient_name = serializers.CharField(max_length=120)
    phone = serializers.RegexField(PHONE_RE, max_length=20)
    line1 = serializers.CharField(max_length=200)
    line2 = serializers.CharField(max_length=200, required=False, allow_blank=True)
    city = serializers.CharField(max_length=80)
    district = serializers.CharField(max_length=80)
    postal_code = serializers.CharField(max_length=12, required=False, allow_blank=True)
    is_default = serializers.BooleanField(required=False)


class _Measurement(serializers.DecimalField):
    """A body measurement in the profile's unit (one decimal); the range check is unit-aware and
    lives in the service. `null` clears it."""

    def __init__(self, **kwargs):
        super().__init__(
            max_digits=5,
            decimal_places=1,
            min_value=0,
            required=False,
            allow_null=True,
            **kwargs,
        )


class MeasurementProfileSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(max_length=60, trim_whitespace=True)
    unit = serializers.ChoiceField(choices=["cm", "in"], default="cm")
    chest = _Measurement()
    waist = _Measurement()
    hip = _Measurement()
    shoulder = _Measurement()
    sleeve = _Measurement()
    length = _Measurement()
    inseam = _Measurement()
    neck = _Measurement()
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True)
    created_at = serializers.DateTimeField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


class AdminUserSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    mobile = serializers.CharField()
    email = serializers.EmailField(allow_null=True)
    kind = serializers.CharField()
    status = serializers.CharField()
    roles = serializers.ListField(child=serializers.CharField())
    created_at = serializers.DateTimeField()


class ScopeSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    role = serializers.CharField(source="role.name")
    store_ids = serializers.ListField(child=serializers.CharField())
    valid_from = serializers.DateTimeField()
    valid_to = serializers.DateTimeField(allow_null=True)


class AdminUserDetailSerializer(AdminUserSerializer):
    scopes = ScopeSerializer(many=True)
    active_sessions = serializers.IntegerField()
    last_login_at = serializers.DateTimeField(allow_null=True)


class AdminUserQuerySerializer(serializers.Serializer):
    search = serializers.CharField(required=False)
    kind = serializers.CharField(required=False)
    status = serializers.CharField(required=False)


class GrantRoleSerializer(serializers.Serializer):
    role = serializers.ChoiceField(
        choices=["cashier", "warehouse", "support", "manager", "finance", "admin"]
    )
    store_ids = serializers.ListField(child=serializers.UUIDField(), required=False, default=list)


class SessionsRevokedSerializer(serializers.Serializer):
    sessions_revoked = serializers.IntegerField()
