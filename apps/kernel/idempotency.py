"""Idempotent execution of state-changing requests, keyed by (scope, key).

Lifecycle of a key: absent -> `in_progress` (committed in its own short transaction BEFORE the
work runs, so a concurrent request sees it) -> `completed` (response stored, replayed on retry).
If the work raises, the key is deleted so the client can retry. Rows expire after 24 hours and
expired rows count as absent.

The work and the `completed` update share one transaction, so the domain write and the stored
response commit or roll back together.
"""

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from django.db import IntegrityError, models, transaction
from django.utils import timezone

from apps.kernel.errors import ApiError
from apps.kernel.jsonutil import to_jsonable

IN_PROGRESS = "in_progress"
COMPLETED = "completed"
KEY_TTL = timedelta(hours=24)
SCOPE_MAX_LENGTH = 255
KEY_MAX_LENGTH = 255
REPLAYED_HEADERS = ("Location", "Content-Location")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IdempotentResult:
    status: int
    body: dict
    headers: dict[str, str]


class IdempotencyConflict(ApiError):
    def __init__(
        self, detail: str = "Idempotency key was already used with a different request."
    ) -> None:
        super().__init__("IDEMPOTENCY_KEY_REUSED", 409, detail)


class IdempotencyInProgress(ApiError):
    def __init__(
        self, detail: str = "A request with this idempotency key is still in progress."
    ) -> None:
        super().__init__("IDEMPOTENCY_IN_PROGRESS", 409, detail)


class IdempotencyKey(models.Model):
    STATES = [(IN_PROGRESS, "In progress"), (COMPLETED, "Completed")]

    scope = models.CharField(max_length=SCOPE_MAX_LENGTH)
    key = models.CharField(max_length=KEY_MAX_LENGTH)
    request_hash = models.CharField(max_length=64)
    state = models.CharField(max_length=16, choices=STATES, default=IN_PROGRESS)
    response_status = models.PositiveSmallIntegerField(null=True, blank=True)
    response_body = models.JSONField(null=True, blank=True)
    response_headers = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        app_label = "kernel"
        constraints = [
            models.UniqueConstraint(fields=["scope", "key"], name="uniq_idempotency_scope_key"),
        ]
        indexes = [models.Index(fields=["expires_at"])]

    def __str__(self) -> str:
        return f"{self.scope} {self.key} [{self.state}]"


def hash_request(method: str, path: str, body: bytes) -> str:
    digest = hashlib.sha256()
    for part in (method.encode(), path.encode(), body):
        digest.update(len(part).to_bytes(8, "big"))  # length-prefix: no ambiguous concatenation
        digest.update(part)
    return digest.hexdigest()


def _storable_headers(headers: dict[str, str]) -> dict[str, str]:
    """Keep only the headers worth replaying (`Location`, `Content-Location`), canonical case."""
    wanted = {name.lower(): name for name in REPLAYED_HEADERS}
    return {wanted[k.lower()]: v for k, v in headers.items() if k.lower() in wanted}


def run_idempotent(
    scope: str,
    key: str,
    request_hash: str,
    fn: Callable[[], IdempotentResult],
) -> IdempotentResult:
    """Run `fn` at most once per (scope, key); replay its stored response on retries.

    The claim commits on its own; `fn` then runs inside `transaction.atomic()` together with the
    `completed` update, so a failing completion rolls the domain write back. On any exception the
    unfinished claim is deleted (best effort: a failing delete is logged, never replaces the
    original error); a claim already `completed` is kept, e.g. when an on_commit hook raises.

    Never call this inside an outer `atomic()`: the claim would not commit before `fn` runs, so
    concurrent requests could not see it and a rollback would be invisible to the claim.
    """
    claimed, replay = _claim(scope, key, request_hash)
    if replay is not None:
        return replay
    try:
        with transaction.atomic():
            result = fn()
            body = to_jsonable(result.body)
            headers = _storable_headers(result.headers)
            IdempotencyKey.objects.filter(pk=claimed.pk).update(
                state=COMPLETED,
                response_status=result.status,
                response_body=body,
                response_headers=headers,
            )
    except BaseException:
        try:
            # Only an unfinished claim: an exception from an on_commit hook arrives here after
            # COMMIT, when the key is already `completed` and the domain write is durable.
            IdempotencyKey.objects.filter(pk=claimed.pk, state=IN_PROGRESS).delete()
        except Exception:
            logger.exception("Could not release idempotency claim %s", claimed)
        raise
    return IdempotentResult(result.status, body, headers)


def _claim(
    scope: str, key: str, request_hash: str
) -> tuple[IdempotencyKey | None, IdempotentResult | None]:
    """Insert the in_progress row (committed on its own) and return `(row, None)`.

    For an existing key return `(None, stored_response)` when completed, else raise.
    """
    while True:
        IdempotencyKey.objects.filter(scope=scope, key=key, expires_at__lte=timezone.now()).delete()
        try:
            with transaction.atomic():
                row = IdempotencyKey.objects.create(
                    scope=scope,
                    key=key,
                    request_hash=request_hash,
                    expires_at=timezone.now() + KEY_TTL,
                )
                return row, None
        except IntegrityError:
            existing = IdempotencyKey.objects.filter(scope=scope, key=key).first()
            if existing is None:  # released between our insert and read: try again
                continue
            if existing.request_hash != request_hash:
                raise IdempotencyConflict() from None
            if existing.state == COMPLETED:
                return None, IdempotentResult(
                    existing.response_status,
                    existing.response_body,
                    existing.response_headers or {},
                )
            raise IdempotencyInProgress() from None
