from __future__ import annotations

import argparse
from pathlib import Path

from copilot.session_log import export_session_markdown


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export a JSONL session log to Markdown.")
    parser.add_argument("input", help="Session JSONL file")
    parser.add_argument("-o", "--output", help="Output Markdown file")
    args = parser.parse_args(argv)
    markdown = export_session_markdown(args.input)
    output = Path(args.output) if args.output else Path(args.input).with_suffix(".md")
    output.write_text(markdown, encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
