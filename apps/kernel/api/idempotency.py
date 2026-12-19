import hashlib

from rest_framework.request import Request
from rest_framework.response import Response

from apps.kernel.errors import ApiError
from apps.kernel.idempotency import (
    KEY_MAX_LENGTH,
    SCOPE_MAX_LENGTH,
    IdempotentResult,
    hash_request,
    run_idempotent,
)


def build_scope(user_id: object, method: str, path: str) -> str:
    """Derive the idempotency scope; the result is always <= SCOPE_MAX_LENGTH characters.

    Rule: `"{user_id or 'anon'}:{method}:{path}"` when that fits, otherwise the same string with
    `path` replaced by its sha256 hex digest (64 chars), which is deterministic and fits because
    a user id (36) and an HTTP method (<= 7 in practice) are short.
    """
    prefix = f"{user_id or 'anon'}:{method}:"
    scope = prefix + path
    if len(scope) <= SCOPE_MAX_LENGTH:
        return scope
    return prefix + hashlib.sha256(path.encode()).hexdigest()


class IdempotentMixin:
    """DRF view mixin: makes `post` idempotent on the `Idempotency-Key` header.

    Subclasses implement `handle_idempotent(request) -> Response` (JSON-serialisable `data`).
    Put the mixin before `APIView` in the bases. Only `Location` and `Content-Location` headers
    are stored and restored on replay.

    Unauthenticated requests are rejected (401) unless a subclass sets `allow_anonymous = True`;
    all anonymous callers share the `anon:` scope, so only do that knowingly.
    Never call `run_idempotent` inside an outer `atomic()`.
    """

    allow_anonymous = False

    def handle_idempotent(self, request: Request) -> Response:
        raise NotImplementedError

    def idempotency_owner(self, request: Request) -> object | None:
        """Who the key belongs to; override for anonymous callers with a private secret (e.g. a
        guest token digest) so two strangers' keys never share the `anon:` scope."""
        return request.user.pk if request.user and request.user.is_authenticated else None

    def idempotency_body(self, request: Request) -> bytes:
        """The bytes that identify "the same request" for replay. Override for multipart uploads,
        whose raw body carries a per-request boundary."""
        return request.body

    def post(self, request: Request, *args, **kwargs) -> Response:
        user_id = self.idempotency_owner(request)
        if user_id is None and not self.allow_anonymous:
            raise ApiError("UNAUTHENTICATED", 401, "Authentication is required.")
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise ApiError("IDEMPOTENCY_KEY_REQUIRED", 400, "Idempotency-Key header is required.")
        if len(key) > KEY_MAX_LENGTH or not (key.isascii() and key.isprintable()):
            raise ApiError(
                "IDEMPOTENCY_KEY_INVALID",
                400,
                f"Idempotency-Key must be printable ASCII of at most {KEY_MAX_LENGTH} characters.",
            )
        scope = build_scope(user_id, request.method, request.path)
        request_hash = hash_request(request.method, request.path, self.idempotency_body(request))

        def run() -> IdempotentResult:
            response = self.handle_idempotent(request)
            return IdempotentResult(response.status_code, response.data, dict(response.headers))

        result = run_idempotent(scope, key, request_hash, run)
        return Response(result.body, status=result.status, headers=result.headers)
