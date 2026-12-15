"""Optimistic-concurrency helpers: `If-Match` parsing and `ETag` rendering.

The ETag of a versioned row is its `version`, quoted (`"3"`). `StaleVersion` raised by
`save_with_version` is rendered as a 412 `VERSION_CONFLICT` problem by the exception handler.
"""

from apps.kernel.errors import ApiError


def require_if_match(request) -> int:
    """Return the version in the `If-Match` header (`"3"` or bare `3`)."""
    raw = request.headers.get("If-Match")
    if raw is None or not raw.strip():
        raise ApiError("IF_MATCH_REQUIRED", 428, "The If-Match header is required.")
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    if not (value.isascii() and value.isdigit()):
        raise ApiError("IF_MATCH_INVALID", 400, "If-Match must be a version number.")
    return int(value)


def etag(version: int) -> str:
    return f'"{version}"'
