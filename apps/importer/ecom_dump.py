"""Reader for an `ecom-main` Django `dumpdata` JSON file (parse only, no mapping).

A dump is one JSON array of `{"model": "app.model", "pk": ..., "fields": {...}}` objects.

Limit: files below `LAZY_THRESHOLD_BYTES` (200 MB) are parsed with `json.load` (one parsed copy
in memory, yielded lazily from that list); larger files are decoded object by object from a
chunked text stream (`json.JSONDecoder.raw_decode`), holding one chunk plus the current object.
`ijson` is deliberately not a dependency. Both paths raise `DumpError` for malformed input.
"""

import json
from collections.abc import Iterator
from pathlib import Path

LAZY_THRESHOLD_BYTES = 200 * 1024 * 1024
CHUNK_CHARS = 1 << 20
MAX_OBJECT_CHARS = 64 << 20  # a single dumped row larger than this is treated as corrupt
_WS = " \t\r\n"


class DumpError(ValueError):
    """The file is not a readable dumpdata array."""


def _check(item) -> dict:
    if (
        not isinstance(item, dict)
        or "model" not in item
        or not isinstance(item.get("fields", {}), dict)
    ):
        raise DumpError("dump entries must be objects with a 'model' and 'fields'")
    return item


def _iter_eager(path: Path) -> Iterator[dict]:
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DumpError(f"not valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise DumpError("a dumpdata file must be a JSON array")
    for item in data:  # lazy: one validated entry per next()
        yield _check(item)


def _iter_lazy(path: Path) -> Iterator[dict]:
    decoder = json.JSONDecoder()
    try:
        with path.open(encoding="utf-8") as handle:
            buffer, eof, started = "", False, False
            while True:
                buffer = buffer.lstrip(_WS + ("," if started else ""))
                if not buffer and not eof:
                    chunk = handle.read(CHUNK_CHARS)
                    eof = not chunk
                    buffer += chunk
                    continue
                if not started:
                    if not buffer.startswith("["):
                        raise DumpError("a dumpdata file must be a JSON array")
                    buffer, started = buffer[1:], True
                    continue
                if buffer.startswith("]"):
                    if buffer[1:].strip(_WS):
                        raise DumpError("trailing data after the JSON array")
                    return
                if not buffer:
                    raise DumpError("unterminated JSON array")
                try:
                    item, end = decoder.raw_decode(buffer)
                except json.JSONDecodeError as exc:
                    if eof:
                        raise DumpError(f"not valid JSON: {exc}") from exc
                    if len(buffer) > MAX_OBJECT_CHARS:
                        raise DumpError("a single dumped object is implausibly large") from exc
                    chunk = handle.read(CHUNK_CHARS)
                    eof = not chunk
                    buffer += chunk
                    continue
                buffer = buffer[end:]
                yield _check(item)
    except UnicodeDecodeError as exc:
        raise DumpError(f"not valid UTF-8: {exc}") from exc


def iter_objects(path: str | Path, *, lazy_threshold: int | None = None) -> Iterator[dict]:
    """Yield the dump's objects one by one (see the module docstring for the size limit)."""
    path = Path(path)
    threshold = LAZY_THRESHOLD_BYTES if lazy_threshold is None else lazy_threshold
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise DumpError(f"cannot read {path}: {exc.strerror}") from exc
    return _iter_eager(path) if size < threshold else _iter_lazy(path)
