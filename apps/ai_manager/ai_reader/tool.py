"""The `run_sql` assistant tool. Registered by `apps.ai_manager.tools` only while enabled."""

from django.conf import settings

from apps.ai_manager import tools
from apps.ai_manager.ai_reader import executor, service

NAME = "run_sql"
_HINTS = {
    "sqlite": "SQLite dialect (dates are text 'YYYY-MM-DD': date('now','-30 day'), "
    "strftime('%Y-%m', placed_day)).",
    "postgresql": "PostgreSQL dialect (CURRENT_DATE, date_trunc('month', placed_day)).",
}


def _handler(args: dict, actor):
    try:
        return service.run_sql(args["sql"], actor)
    except service.SqlRefused as exc:
        raise tools.ToolDenied(str(exc)) from None
    except service.SqlInvalid as exc:
        raise tools.ToolArgError(str(exc)) from None


def _describe(actor) -> str:
    return (
        "Ask the business data with ONE read-only SELECT (or WITH ... SELECT), "
        f"{_HINTS[executor.vendor()]} Prefer the dedicated tools and reports when one fits. "
        "Only the views below exist (no other table); no comments, semicolons, PRAGMA or writes; "
        f"at most {settings.AI_SQL_MAX_ROWS} rows come back, so aggregate and filter. Money "
        "columns are in the order currency. If the call returns an error, fix the query once; "
        "never retry the same SQL. Views:\n" + service.schema_text(actor)
    )


def build() -> tools.Tool:
    return tools.Tool(
        NAME,
        "Run a read-only SQL query over curated business views.",
        tools._obj({"sql": {"type": "string", "maxLength": 4000}}, ["sql"]),
        frozenset({"admin", "manager", "finance"}),
        _handler,
        describe=_describe,
        max_invalid_per_turn=2,
    )
