"""Pure date helpers for fiscal periods (importable from migrations)."""

import calendar
from datetime import date, timedelta


def month_ranges(start: date, end: date) -> list[tuple[int, str, date, date]]:
    """Calendar-month periods covering [start, end]: (number, name 'YYYY-MM', first, last)."""
    out, cur, n = [], start, 1
    while cur <= end:
        last = date(cur.year, cur.month, calendar.monthrange(cur.year, cur.month)[1])
        last = min(last, end)
        out.append((n, f"{cur:%Y-%m}", cur, last))
        cur = last + timedelta(days=1)
        n += 1
    return out
