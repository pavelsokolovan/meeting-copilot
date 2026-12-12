"""Print opted-in JSONL miss records as reviewable detector test rows."""

from __future__ import annotations

import json
from pathlib import Path
import sys


def main() -> int:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("local/misses.jsonl")
    if not source.is_file():
        print(f"Miss file not found: {source}", file=sys.stderr)
        return 2
    with source.open(encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            try:
                row = json.loads(line)
                lang = row["lang"]
                text = row["text"]
                outcome = row["auto_outcome"]
                manual_ask = row["manual_ask"]
                if not all(isinstance(value, str) for value in (lang, text, outcome, manual_ask)):
                    raise ValueError("record fields must be strings")
            except (json.JSONDecodeError, KeyError, ValueError) as error:
                print(
                    f"Invalid miss record at line {line_number}: {error}",
                    file=sys.stderr,
                )
                return 2
            print(
                f"({lang!r}, {text!r}, 'questions', None), "
                f"# {outcome}; manual: {manual_ask!r}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
