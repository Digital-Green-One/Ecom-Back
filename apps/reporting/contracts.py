"""Public surface of reporting: other modules (ai_manager) call reports only through here."""

from datetime import date

from apps.reporting import selectors

REPORT_NAMES = tuple(selectors.REPORTS)


def run_report(
    name: str,
    start: date | None = None,
    end: date | None = None,
    limit: int = 20,
    threshold: int = 5,
) -> dict:
    """`{"name", "start", "end", "columns", "rows"}`; cached briefly. 404 REPORT_NOT_FOUND."""
    return selectors.run(name, start, end, limit, threshold)


def allowed_roles(name: str) -> frozenset[str]:
    """Roles that may run the report `name` (the report endpoints enforce the same rule)."""
    return selectors.allowed_roles(name)
