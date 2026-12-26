"""Import of local measurements into usine.evidence results.

Sources read here:
- the model bench journal (one JSON object per trial: model, ticket, ok, duration...), role "coder";
- nothing else yet: production call journals only record that a call answered, not that the work was accepted,
  so they are NOT converted into successes (see work_success_note).
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from pathlib import Path

from ..backlog_map import K_BENCH_ATTEMPT, K_BENCH_MODEL, K_BENCH_SECONDS, K_BENCH_SPEED, LEGACY_CALL_JOURNAL
from . import Result

BENCH_ROLE = "coder"  # the bench replays real tickets with the developer role only


def work_success_note() -> str:
    return (
        f"Call journals ({LEGACY_CALL_JOURNAL}) record that a model answered. They are not counted as work successes: "
        "a plan can be refused after a successful call. Only accepted plans and delivered tickets count."
    )


def _bench_rows(path: str | Path) -> list[dict]:
    rows: list[dict] = []
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _row_key(row: dict) -> tuple | None:
    """One trial: when it ended (to the second), which ticket, which attempt, which model. A row without a time or a ticket
    cannot be told apart from another one, so it has no key and is never treated as a duplicate."""
    t, ticket = row.get("t"), row.get("ticket")
    if not t or not ticket:
        return None
    return (t, ticket, row.get(K_BENCH_ATTEMPT), row.get(K_BENCH_MODEL) or row.get("model"))


def load_bench_many(paths: list[str | Path]) -> list[Result]:
    """One Result per model over several result files. The platform's file of a project and the old factory's file hold the
    SAME trials (13/12: 169 of 169 lines were in both), so a trial seen in several files is counted once."""
    ok: dict[str, int] = defaultdict(int)
    n: dict[str, int] = defaultdict(int)
    secs: dict[str, list[float]] = defaultdict(list)
    speed: dict[str, list[float]] = defaultdict(list)
    seen: set[tuple] = set()
    for path in paths:
        for row in _bench_rows(path):
            model = row.get(K_BENCH_MODEL) or row.get("model")
            verdict = row.get("ok")
            if not model or verdict is None:
                continue
            key = _row_key(row)
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            n[model] += 1
            ok[model] += bool(verdict)
            d, v = row.get(K_BENCH_SECONDS), row.get(K_BENCH_SPEED)
            if isinstance(d, (int, float)) and not isinstance(d, bool) and d >= 0:
                secs[model].append(float(d))
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                speed[model].append(float(v))
    return [
        Result(
            m, BENCH_ROLE, "local_bench", ok[m], n[m], harness="aider (diff)", note="real tickets replayed",
            median_s=round(statistics.median(secs[m]), 1) if secs[m] else None,
            tokens_s=round(statistics.median(speed[m]), 1) if speed[m] else None,
        )
        for m in sorted(n)
    ]


def load_bench(path: str | Path) -> list[Result]:
    """One Result per model, summing the trials of one bench journal. Rows without a model or a verdict are skipped."""
    return load_bench_many([path])
