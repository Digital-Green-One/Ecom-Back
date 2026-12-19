"""Token encryption at rest. `GOOGLE_TOKEN_ENCRYPTION_KEY` is a comma-separated list of Fernet
keys: the first encrypts, every key decrypts (rotation: prepend a new key, run
`manage.py google_reencrypt_tokens`, then drop the old key). No default, never logged."""

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings

from apps.kernel.errors import ApiError


def _keys() -> list[str]:
    return [k.strip() for k in (settings.GOOGLE_TOKEN_ENCRYPTION_KEY or "").split(",") if k.strip()]


def validate_key_setting() -> str | None:
    """Return a problem description, or None when the configured key list is usable."""
    keys = _keys()
    if not keys:
        return "GOOGLE_TOKEN_ENCRYPTION_KEY is required when Google is enabled."
    try:
        for key in keys:
            Fernet(key.encode())
    except (ValueError, TypeError):
        return (
            "GOOGLE_TOKEN_ENCRYPTION_KEY must be Fernet keys (32 url-safe base64 bytes), "
            "comma separated."
        )
    return None


def _fernet() -> MultiFernet:
    if validate_key_setting() is not None:
        raise ApiError(
            "GOOGLE_NOT_CONFIGURED", 503, "Google integration is not configured on this server."
        )
    return MultiFernet([Fernet(k.encode()) for k in _keys()])


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise ApiError(
            "GOOGLE_RECONNECT_REQUIRED",
            409,
            "Stored Google credentials cannot be read; disconnect and connect again.",
        ) from None


def rotate(token: str) -> str:
    """Re-encrypt `token` with the primary key."""
    return _fernet().rotate(token.encode()).decode()
