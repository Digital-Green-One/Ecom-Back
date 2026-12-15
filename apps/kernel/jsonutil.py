"""One JSON policy for every payload stored in a JSONField (outbox, audit, idempotency).

`to_jsonable` is applied at the call site BEFORE any row is written, so an unsupported value
raises `TypeError` and leaves nothing behind. `Decimal` and `UUID` become strings, `datetime` and
`date` become ISO 8601. `Money` is not accepted: pass `str(money.amount)` and the currency.
NaN and Infinity raise `ValueError` (Postgres JSONB rejects them; SQLite would not).
Non-string dict keys (int, float, bool, None) are coerced to strings by `json.dumps`.
"""

import json

from django.core.serializers.json import DjangoJSONEncoder


def to_jsonable(value: object) -> object:
    """Return `value` as a plain JSON structure.

    Raises `TypeError` for unsupported types and `ValueError` for NaN or Infinity.
    """
    try:
        return json.loads(json.dumps(value, cls=DjangoJSONEncoder, allow_nan=False))
    except TypeError as exc:
        raise TypeError(f"{exc} (value is not JSON serialisable)") from exc
    except ValueError as exc:
        raise ValueError(f"{exc} (NaN or Infinity is not allowed in JSON)") from exc
