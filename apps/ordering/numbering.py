"""Order numbers: `ORD-YYMMDD-XXXXXX`, random suffix, uniqueness enforced by the database.

No counter row to lock (a hot spot under load) and no check-then-increment race: `create_order`
retries with a fresh suffix when the unique constraint rejects a collision.
"""

import secrets
from datetime import datetime

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
SUFFIX_LENGTH = 6
MAX_ATTEMPTS = 8


def new_number(now: datetime) -> str:
    suffix = "".join(secrets.choice(ALPHABET) for _ in range(SUFFIX_LENGTH))
    return f"ORD-{now:%y%m%d}-{suffix}"
