"""Orchestrates one `run_sql` call: gate, rate limit, validate, execute, audit. Every attempt
(rejected, failed or ok) leaves a `SqlQueryLog` row with the SQL text, row count and duration."""

import time

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.ai_manager.ai_reader import datasets, executor, validator
from apps.ai_manager.models import SqlQueryLog
from apps.kernel.actor import Actor


class SqlRefused(Exception):
    """Not a problem with the SQL itself (disabled, rate limited, no role): logged as denied."""


class SqlInvalid(ValueError):
    """Rejected or failed query; the message goes back to the model for ONE bounded retry."""


def enabled() -> bool:
    return bool(settings.AI_SQL_ENABLED) and executor.is_configured()


def allowed_views(actor: Actor) -> list[datasets.DataView]:
    return datasets.views_for(actor.roles)


def _rate_limit(actor: Actor) -> None:
    limit = settings.AI_SQL_RATE_PER_MINUTE
    key = f"ai_sql:{actor.user_id}:{int(time.time() // 60)}"
    cache.add(key, 0, timeout=90)
    if cache.incr(key) > limit:
        raise SqlRefused(f"rate limit: at most {limit} SQL queries per minute")


def _log(actor, dialect, sql, executed, status, error="", rows=0, started=0.0):
    SqlQueryLog.objects.create(
        user_id=actor.user_id,
        roles=",".join(sorted(actor.roles))[:120],
        dialect=dialect,
        sql=sql[: validator.MAX_SQL_CHARS + 100],
        executed_sql=executed[: validator.MAX_SQL_CHARS + 100],
        status=status,
        error=error[:255],
        row_count=rows,
        duration_ms=int((time.monotonic() - started) * 1000),
    )


def run_sql(sql, actor: Actor) -> dict:
    if not enabled():
        raise SqlRefused("SQL queries are not enabled")
    views = allowed_views(actor)
    if not views:
        raise SqlRefused("SQL queries are not available to this role")
    _rate_limit(actor)
    started = time.monotonic()
    dialect = executor.vendor()
    names = {v.name for v in views}
    proposed = sql if isinstance(sql, str) else ""
    executed = ""
    try:
        checked = validator.validate(sql, dialect, names, executor.reserved_names())
        executed = validator.limit_sql(checked, dialect, settings.AI_SQL_MAX_ROWS)
        result = executor.execute(
            executed,
            names | checked.ctes,  # a CTE can never share a real table's name (validator)
            settings.AI_SQL_MAX_ROWS,
            settings.AI_SQL_TIMEOUT_SECONDS,
        )
    except validator.SqlRejected as exc:
        _log(actor, dialect, proposed, executed, SqlQueryLog.Status.REJECTED, str(exc), 0, started)
        raise SqlInvalid(f"query rejected: {exc}") from None
    except executor.QueryTimeout as exc:
        _log(actor, dialect, proposed, executed, SqlQueryLog.Status.TIMEOUT, str(exc), 0, started)
        raise SqlInvalid(f"{exc}; aggregate or filter more") from None
    except executor.QueryFailed as exc:
        _log(actor, dialect, proposed, executed, SqlQueryLog.Status.ERROR, str(exc), 0, started)
        raise SqlInvalid(str(exc)) from None
    _log(actor, dialect, proposed, executed, SqlQueryLog.Status.OK, "", len(result.rows), started)
    return {
        "columns": result.columns,
        "rows": result.rows,
        "truncated": result.truncated,
        "row_count": len(result.rows),
        "read_only": True,
        "ran_at": timezone.now().isoformat(timespec="seconds"),
    }


def schema_text(actor: Actor) -> str:
    return datasets.describe(allowed_views(actor))
