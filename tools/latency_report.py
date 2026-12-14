from __future__ import annotations

import argparse
import json
from pathlib import Path


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    if len(values) == 1:
        return values[0]
    position = (len(values) - 1) * pct / 100.0
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    fraction = position - lower
    return values[lower] * (1 - fraction) + values[upper] * fraction


def stage(record: dict, start: str, end: str) -> float | None:
    left = record.get(start)
    right = record.get(end)
    if left is None or right is None:
        return None
    return max(0.0, float(right) - float(left))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize Meeting Copilot answer latency.")
    parser.add_argument("files", nargs="+", help="*.metrics.jsonl files")
    args = parser.parse_args(argv)
    records: list[dict] = []
    for name in args.files:
        path = Path(name)
        for line in path.read_text(encoding="utf-8").splitlines():
            if line:
                record = json.loads(line)
                if record.get("style") != "regenerate":
                    records.append(record)

    groups: dict[str, list[float]] = {}
    for record in records:
        backend = record.get("backend", "unknown")
        trigger = record.get("trigger", "manual")
        measure = stage(record, "t_speech_end", "t_ui_first_text")
        if trigger == "manual":
            measure = stage(record, "t_request", "t_ui_first_text")
        if measure is not None:
            groups.setdefault(f"{trigger}/{backend}", []).append(measure)

    for group in sorted(groups):
        values = groups[group]
        p50 = percentile(values, 50)
        p95 = percentile(values, 95)
        if p50 is not None and p95 is not None:
            print(f"{group}: count={len(values)}, p50={p50:.3f}s, p95={p95:.3f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
