"""Verify the exact contents of an extracted release ZIP."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Iterable


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_FILE_NAMES = {
    "deepgram-usage.json",
    "first-run-complete",
    "ui-settings.json",
}
FORBIDDEN_DIRECTORIES = {
    ".cache",
    "huggingface",
    "knowledge",
    "logs",
    "sessions",
}
SECRET_PATTERNS = (
    ("Anthropic key", re.compile(rb"sk-ant-[A-Za-z0-9_-]{12,}")),
    ("Deepgram-style key", re.compile(rb"(?<![0-9A-Fa-f])[0-9A-Fa-f]{40}(?![0-9A-Fa-f])")),
)
WARNING_SIZE_BYTES = 250 * 1024 * 1024
MAX_SIZE_BYTES = int(1.5 * 1024 * 1024 * 1024)
SCANNED_TEXT_SUFFIXES = {
    ".cfg",
    ".env",
    ".ini",
    ".json",
    ".md",
    ".py",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
}


def _size_of_files(paths: Iterable[Path]) -> int:
    return sum(path.stat().st_size for path in paths if path.is_file())


def inspect_tree(package: Path) -> list[str]:
    if not package.is_dir():
        return [f"package directory does not exist: {package}"]

    errors: list[str] = []
    for path in package.rglob("*"):
        relative = path.relative_to(package)
        name = path.name
        lowered_name = name.lower()
        parts = {part.lower() for part in relative.parts[:-1]}
        if path.is_dir() and lowered_name in FORBIDDEN_DIRECTORIES:
            errors.append(f"forbidden directory: {relative}")
            continue
        if parts & FORBIDDEN_DIRECTORIES:
            continue
        if path.is_dir():
            continue

        suffix = path.suffix.lower()
        if (
            lowered_name == ".env"
            or lowered_name.startswith(".env.")
            or suffix in {".key", ".pem", ".bin", ".jsonl", ".log", ".wav"}
            or lowered_name in FORBIDDEN_FILE_NAMES
        ):
            errors.append(f"forbidden file: {relative}")
            continue
        try:
            data = path.read_bytes()
        except OSError as error:
            errors.append(f"could not read {relative}: {error}")
            continue
        if (
            suffix not in SCANNED_TEXT_SUFFIXES
            or any(part.lower().endswith(".dist-info") for part in relative.parts)
            or b"\0" in data
        ):
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(data):
                errors.append(f"{label} pattern in: {relative}")
    return errors


def _run_gitleaks(executable: Path, package: Path) -> None:
    subprocess.run(
        [
            str(executable),
            "dir",
            str(package),
            "--config",
            str(ROOT / ".gitleaks.toml"),
            "--no-banner",
            "--redact",
            "--exit-code",
            "1",
        ],
        cwd=ROOT,
        check=True,
        timeout=120,
    )


def _smoke_test(executable: Path, expected_version: str) -> str:
    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as stream:
        capture_path = Path(stream.name)
    environment = os.environ.copy()
    environment["MEETING_COPILOT_VERSION_CAPTURE"] = str(capture_path)
    try:
        result = subprocess.run(
            [str(executable), "--version"],
            cwd=executable.parent,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        captured = (
            capture_path.read_text(encoding="utf-8")
            if capture_path.exists()
            else ""
        )
    finally:
        capture_path.unlink(missing_ok=True)
    output = (result.stdout + result.stderr + captured).strip()
    if result.returncode != 0:
        raise RuntimeError(
            f"--version exited with {result.returncode}; output: {output!r}"
        )
    if expected_version not in output:
        raise RuntimeError(
            f"--version did not print {expected_version!r}; output: {output!r}"
        )
    return output


def _human_size(size: int) -> str:
    if size >= 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024 * 1024):.2f} GiB"
    return f"{size / (1024 * 1024):.2f} MiB"


def verify(
    package: Path,
    archive: Path,
    expected_version: str,
    gitleaks_executable: Path,
) -> tuple[str, int, int, str]:
    errors = inspect_tree(package)
    if errors:
        raise RuntimeError("\n".join(errors))

    executables = list(package.rglob("meeting-copilot.exe"))
    if len(executables) != 1:
        raise RuntimeError(
            f"expected exactly one meeting-copilot.exe, found {len(executables)}"
        )
    executable = executables[0]

    version_files = list(package.rglob("version.txt"))
    if len(version_files) != 1:
        raise RuntimeError(f"expected exactly one version.txt, found {len(version_files)}")
    stamped_version = version_files[0].read_text(encoding="ascii").strip()
    if stamped_version != expected_version:
        raise RuntimeError(
            f"version.txt contains {stamped_version!r}, expected {expected_version!r}"
        )

    if not gitleaks_executable.is_file():
        raise RuntimeError(f"gitleaks executable not found: {gitleaks_executable}")
    _run_gitleaks(gitleaks_executable, package)
    smoke_output = _smoke_test(executable, expected_version)

    unpacked_size = _size_of_files(package.rglob("*"))
    if not archive.is_file():
        raise RuntimeError(f"release archive does not exist: {archive}")
    zipped_size = archive.stat().st_size
    if zipped_size > MAX_SIZE_BYTES:
        raise RuntimeError(
            f"ZIP is {_human_size(zipped_size)}, above the 1.5 GiB limit"
        )
    if zipped_size > WARNING_SIZE_BYTES:
        print(
            f"::warning::ZIP is {_human_size(zipped_size)}, above the 250 MiB "
            "warning threshold"
        )
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return smoke_output, unpacked_size, zipped_size, digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--gitleaks", type=Path, default=Path("gitleaks.exe"))
    args = parser.parse_args()
    try:
        smoke_output, unpacked_size, zipped_size, digest = verify(
            args.package.resolve(),
            args.archive.resolve(),
            args.version,
            args.gitleaks.resolve(),
        )
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Package verification failed: {error}\n")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    lines = [
        f"- Version: `{args.version}`",
        f"- Unpacked size: {_human_size(unpacked_size)}",
        f"- Zipped size: {_human_size(zipped_size)}",
        f"- SHA-256: `{digest}`",
        f"- Smoke test: `{smoke_output}`",
    ]
    if summary:
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write("## Release package\n\n")
            stream.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
