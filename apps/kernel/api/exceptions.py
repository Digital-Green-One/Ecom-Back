"""RFC 7807 `application/problem+json` error rendering for the whole API.

Every error body has `{type, title, status, code, detail, request_id}`; validation errors add an
`errors` map. `code` is the stable machine-readable identifier clients branch on.
"""

import logging
from http import HTTPStatus

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import RequestDataTooBig
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404, HttpRequest, JsonResponse
from django.views.defaults import server_error as django_server_error
from rest_framework import exceptions as drf
from rest_framework.response import Response
from rest_framework.views import APIView, set_rollback

from apps.kernel.context import get_context
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion

logger = logging.getLogger(__name__)

PROBLEM_CONTENT_TYPE = "application/problem+json"
API_PREFIX = "/api/"


def _title(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def problem_body(
    code: str, status: int, detail: str = "", *, request_id: str | None = None, **extra
) -> dict:
    return {
        "type": f"urn:retail-platform:problem:{code}",
        "title": _title(status),
        "status": status,
        "code": code,
        "detail": detail or _title(status),
        "request_id": get_context().request_id if request_id is None else request_id,
        **extra,
    }


def _plain(detail):
    """Convert DRF `ErrorDetail` trees into plain JSON-friendly structures."""
    if isinstance(detail, dict):
        return {str(key): _plain(value) for key, value in detail.items()}
    if isinstance(detail, list | tuple):
        return [_plain(value) for value in detail]
    return str(detail)


def _classify(exc: Exception) -> tuple[str, int, str, dict]:
    """Map an exception to `(code, status, detail, extra body fields)`."""
    if isinstance(exc, ApiError):
        return exc.code, exc.status, exc.detail, exc.extra
    if isinstance(exc, StaleVersion):
        return "VERSION_CONFLICT", 412, "The resource was modified by someone else.", {}
    if isinstance(exc, DjangoValidationError):
        # Domain/model validation raised by services: same shape as serializer errors.
        errors = (
            exc.message_dict if hasattr(exc, "error_dict") else {"non_field_errors": exc.messages}
        )
        return "VALIDATION_ERROR", 400, "Request validation failed.", {"errors": _plain(errors)}
    if isinstance(exc, drf.ValidationError):
        errors = _plain(exc.detail)
        if not isinstance(errors, dict):
            errors = {"non_field_errors": errors}
        return "VALIDATION_ERROR", 400, "Request validation failed.", {"errors": errors}
    if isinstance(exc, drf.NotAuthenticated | drf.AuthenticationFailed):
        return "UNAUTHENTICATED", 401, str(exc.detail), {}
    if isinstance(exc, drf.PermissionDenied | DjangoPermissionDenied):
        detail = exc.detail if isinstance(exc, drf.APIException) else ""
        return "FORBIDDEN", 403, str(detail), {}
    if isinstance(exc, drf.NotFound | Http404):
        detail = exc.detail if isinstance(exc, drf.APIException) else ""
        return "NOT_FOUND", 404, str(detail), {}
    if isinstance(exc, RequestDataTooBig):
        return "PAYLOAD_TOO_LARGE", 413, "Request body is too large.", {}
    if isinstance(exc, drf.Throttled):
        return "THROTTLED", 429, str(exc.detail), {}
    if isinstance(exc, drf.APIException):
        return str(exc.default_code).upper(), exc.status_code, str(exc.detail), {}
    return "INTERNAL_ERROR", 500, "An unexpected error occurred.", {}


def problem_exception_handler(exc: Exception, context: dict) -> Response:
    """DRF `EXCEPTION_HANDLER`: renders every exception as problem+json, never raises."""
    request_id = get_context().request_id
    code, status, detail, extra = _classify(exc)
    if code == "INTERNAL_ERROR":
        logger.error("Unhandled exception request_id=%s", request_id, exc_info=exc)
    headers = {}
    if auth_header := getattr(exc, "auth_header", None):
        headers["WWW-Authenticate"] = auth_header
    if isinstance(exc, drf.Throttled) and exc.wait is not None:
        headers["Retry-After"] = str(int(exc.wait))
    set_rollback()
    return Response(
        problem_body(code, status, detail, request_id=request_id, **extra),
        status=status,
        headers=headers,
        content_type=PROBLEM_CONTENT_TYPE,
    )


class ApiNotFoundView(APIView):
    """Catch-all under `/api/`: unknown URLs get a problem+json 404 for every HTTP method."""

    authentication_classes: list = []
    permission_classes: list = []
    throttle_classes: list = []

    def initial(self, request, *args, **kwargs):
        raise drf.NotFound()


def server_error(request: HttpRequest):
    """Django `handler500` for errors raised outside DRF views (middleware, plain views)."""
    if not request.path.startswith(API_PREFIX):
        return django_server_error(request)
    request_id = get_context().request_id
    logger.error("Unhandled exception request_id=%s", request_id)
    return JsonResponse(
        problem_body("INTERNAL_ERROR", 500, "An unexpected error occurred.", request_id=request_id),
        status=500,
        content_type=PROBLEM_CONTENT_TYPE,
    )
