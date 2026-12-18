import argparse
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest


TOOLS = Path(__file__).resolve().parents[1] / "tools"


def _load(name: str):
    spec = spec_from_file_location(name, TOOLS / f"{name}.py")
    assert spec and spec.loader
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_tool = _load("build")
verify_tool = _load("verify_package")


@pytest.mark.parametrize(
    ("version", "numeric"),
    [
        ("0.1.0", (0, 1, 0)),
        ("12.3.4-rc1", (12, 3, 4)),
        ("12.3.4-dev.5+1a2b3c4", (12, 3, 4)),
    ],
)
def test_parse_version_accepts_release_and_working_versions(version, numeric):
    assert build_tool.parse_version(version) == numeric


@pytest.mark.parametrize("version", ["v1.2.3", "1.2", "1.02.3", "70000.0.0"])
def test_parse_version_rejects_unsafe_versions(version):
    with pytest.raises(argparse.ArgumentTypeError):
        build_tool.parse_version(version)


def test_inspect_tree_accepts_clean_package(tmp_path):
    (tmp_path / "_internal").mkdir()
    (tmp_path / "meeting-copilot.exe").write_bytes(b"binary")
    (tmp_path / "version.txt").write_text("0.1.0\n", encoding="ascii")

    assert verify_tool.inspect_tree(tmp_path) == []


@pytest.mark.parametrize(
    ("relative_path", "content"),
    [
        pytest.param(".env", b"key=value", id="dotenv"),
        pytest.param("private.key", b"secret", id="private-key"),
        pytest.param("knowledge/profile.txt", b"personal", id="knowledge"),
        pytest.param("logs/app.log", b"details", id="logs"),
        pytest.param("session.jsonl", b"{}", id="session"),
        pytest.param("model.bin", b"model", id="model"),
        pytest.param(
            "config.txt",
            b"sk-ant-" + b"a" * 12,
            id="anthropic-pattern",
        ),
        pytest.param(
            "keys.txt",
            b"0123456789abcdef" * 2 + b"01234567",
            id="deepgram-pattern",
        ),
    ],
)
def test_inspect_tree_rejects_forbidden_content(
    tmp_path, relative_path, content
):
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)

    assert verify_tool.inspect_tree(tmp_path)
