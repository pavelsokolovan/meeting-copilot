"""Build the portable Meeting Copilot package."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
VERSION_PATTERN = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\."
    r"(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*))?"
    r"(?:\+[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?$"
)
VERSION_ASSIGNMENT_PATTERN = re.compile(
    r'(?m)^__version__\s*=\s*["\'][^"\']+["\']\s*$'
)


def parse_version(value: str) -> tuple[int, int, int]:
    match = VERSION_PATTERN.fullmatch(value)
    if not match:
        raise argparse.ArgumentTypeError(
            "version must be SemVer-like: X.Y.Z, optionally with -prerelease "
            "or +build metadata"
        )
    numeric = tuple(int(match.group(name)) for name in ("major", "minor", "patch"))
    if any(part > 65535 for part in numeric):
        raise argparse.ArgumentTypeError(
            "numeric version components must be no greater than 65535"
        )
    return numeric


def _write_version_info(path: Path, numeric: tuple[int, int, int], version: str) -> None:
    path.write_text(
        f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({numeric[0]}, {numeric[1]}, {numeric[2]}, 0),
    prodvers=({numeric[0]}, {numeric[1]}, {numeric[2]}, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x4,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          StringStruct('CompanyName', 'Meeting Copilot contributors'),
          StringStruct('FileDescription', 'Meeting Copilot'),
          StringStruct('FileVersion', '{version}'),
          StringStruct('InternalName', 'meeting-copilot'),
          StringStruct('OriginalFilename', 'meeting-copilot.exe'),
          StringStruct('ProductName', 'Meeting Copilot'),
          StringStruct('ProductVersion', '{version}')
        ]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""",
        encoding="utf-8",
    )


def build(version: str) -> Path:
    numeric = parse_version(version)
    if os.name != "nt":
        raise RuntimeError("the portable release must be built on Windows x64")
    if sys.maxsize <= 2**32:
        raise RuntimeError("a 64-bit Python runtime is required")

    output = ROOT / "dist" / "meeting-copilot"
    pyinstaller_output = ROOT / "build" / "release"
    pyinstaller_work = ROOT / "build" / "release-work"
    init_path = ROOT / "src" / "copilot" / "__init__.py"
    version_info_path = ROOT / "packaging" / "version_info.txt"
    original_init = init_path.read_text(encoding="utf-8")
    original_version_info = version_info_path.read_text(encoding="utf-8")
    stamped_init, replacements = VERSION_ASSIGNMENT_PATTERN.subn(
        f'__version__ = "{version}"', original_init
    )
    if replacements != 1:
        raise RuntimeError("could not stamp src/copilot/__init__.py")

    environment = os.environ.copy()
    environment.pop("ANTHROPIC_API_KEY", None)
    environment.pop("DEEPGRAM_API_KEY", None)
    try:
        init_path.write_text(stamped_init, encoding="utf-8")
        _write_version_info(version_info_path, numeric, version)
        shutil.rmtree(output, ignore_errors=True)
        shutil.rmtree(pyinstaller_output, ignore_errors=True)
        shutil.rmtree(pyinstaller_work, ignore_errors=True)
        pyinstaller_output.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--clean",
                "--noconfirm",
                "--distpath",
                str(pyinstaller_output),
                "--workpath",
                str(pyinstaller_work),
                str(ROOT / "packaging" / "meeting_copilot.spec"),
            ],
            cwd=ROOT,
            env=environment,
            check=True,
        )

        built_package = pyinstaller_output / "MeetingCopilot"
        executable = built_package / "meeting-copilot.exe"
        if not executable.is_file():
            raise RuntimeError("PyInstaller did not create meeting-copilot.exe")
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(built_package), output)
        (output / "version.txt").write_text(f"{version}\n", encoding="ascii")
        if not list(output.rglob("vcruntime140.dll")):
            raise RuntimeError("the package is missing vcruntime140.dll")
    finally:
        init_path.write_text(original_init, encoding="utf-8")
        version_info_path.write_text(original_version_info, encoding="utf-8")
        shutil.rmtree(pyinstaller_output, ignore_errors=True)
        shutil.rmtree(pyinstaller_work, ignore_errors=True)

    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        output = build(args.version)
    except (
        argparse.ArgumentTypeError,
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Build failed: {error}\n")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
