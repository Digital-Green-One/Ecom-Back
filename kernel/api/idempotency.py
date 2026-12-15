from rest_framework.request import Request
from rest_framework.response import Response

from kernel.errors import ApiError
from kernel.idempotency import hash_request, run_idempotent


class IdempotentMixin:
    """DRF view mixin: makes `post` idempotent on the `Idempotency-Key` header.

    Subclasses implement `handle_idempotent(request) -> Response` (JSON-serialisable `data`).
    Put the mixin before `APIView` in the bases.
    """

    def handle_idempotent(self, request: Request) -> Response:
        raise NotImplementedError

    def post(self, request: Request, *args, **kwargs) -> Response:
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise ApiError("IDEMPOTENCY_KEY_REQUIRED", 400, "Idempotency-Key header is required.")
        user_id = request.user.pk if request.user and request.user.is_authenticated else None
        scope = f"{user_id or 'anon'}:{request.method}:{request.path}"
        request_hash = hash_request(request.method, request.path, request.body)

        def run() -> tuple[int, dict]:
            response = self.handle_idempotent(request)
            return response.status_code, response.data

        status, body = run_idempotent(scope, key, request_hash, run)
        return Response(body, status=status)
