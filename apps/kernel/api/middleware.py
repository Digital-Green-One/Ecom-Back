import ipaddress
import re
import uuid

from django.conf import settings
from django.http import HttpRequest, HttpResponse

from apps.kernel.context import reset_context, set_context

REQUEST_ID_HEADER = "X-Request-ID"
# Same pattern as the BFF (frontend/src/lib/proxy.ts) so an id it forwards is kept, not replaced.
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._-]{8,64}")


def _request_id(value: str | None) -> str:
    """The client's id if it matches `REQUEST_ID_RE`, else a fresh uuid4."""
    if value and REQUEST_ID_RE.fullmatch(value):
        return value
    return str(uuid.uuid4())


def _client_ip(request: HttpRequest) -> str:
    """REMOTE_ADDR, or with `TRUSTED_PROXY_COUNT = n > 0` the n-th entry from the right of
    X-Forwarded-For (the address the outermost trusted proxy saw). Never trusted by default.

    With fewer than n entries the leftmost one would be client-supplied (the chain is not what the
    deployment promised), so fall back to REMOTE_ADDR."""
    remote = request.META.get("REMOTE_ADDR", "")
    proxies = getattr(settings, "TRUSTED_PROXY_COUNT", 0)
    if proxies <= 0:
        return remote
    hops = [h.strip() for h in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if h.strip()]
    if len(hops) < proxies:
        return remote
    candidate = hops[-proxies]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return remote


class RequestContextMiddleware:
    """Sets the request id and client IP in the request context and echoes `X-Request-ID`.

    Keep it first in MIDDLEWARE so every response, including error responses produced by later
    middleware or Django's exception handling, carries the header.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request_id = _request_id(request.headers.get(REQUEST_ID_HEADER))
        set_context(request_id=request_id, ip=_client_ip(request))
        try:
            response = self.get_response(request)
        finally:
            reset_context()
        response[REQUEST_ID_HEADER] = request_id
        return response
