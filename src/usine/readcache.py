"""Read-only JSON reads, kept in memory while the file does not change (size + date).

The dashboard rereads hundreds of small files (tickets of the code factories, backlog) on every request: reading and
decoding them was most of the cost of a response. Here only one `stat` per file is paid; the content is read again as
soon as the size or the date changes. The returned object is SHARED: never modify it (to write, read the file again
with `json.loads`)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

_MAX = 20000
_lock = threading.Lock()
_cache: dict[str, tuple[tuple[int, int], Any]] = {}


def load_json(path: str | Path, *, signature: tuple[int, int] | None = None) -> Any:
    """JSON content of the file (utf-8, BOM tolerated). Raises OSError or ValueError like `json.loads(read_text())`.
    `signature` = (size, date in ns) when the caller already did the `stat`."""
    p = str(path)
    if signature is None:
        st = Path(path).stat()
        signature = (st.st_size, st.st_mtime_ns)
    with _lock:
        hit = _cache.get(p)
    if hit is not None and hit[0] == signature:
        return hit[1]
    value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    with _lock:
        if len(_cache) >= _MAX:
            _cache.clear()
        _cache[p] = (signature, value)
    return value
