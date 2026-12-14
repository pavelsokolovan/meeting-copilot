from __future__ import annotations

import argparse
import csv
import psutil
import time


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sample a Meeting Copilot process.")
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--output", default="soak.csv")
    args = parser.parse_args(argv)

    process = psutil.Process(args.pid)
    end = time.monotonic() + args.seconds
    with open(args.output, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "cpu_percent", "rss_mb", "thread_count"])
        while time.monotonic() < end:
            with process.oneshot():
                writer.writerow([
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    process.cpu_percent(interval=None),
                    process.memory_info().rss / 1024 / 1024,
                    process.num_threads(),
                ])
            handle.flush()
            time.sleep(5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
