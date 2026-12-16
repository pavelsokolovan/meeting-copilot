import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from copilot.stt.model_download import (
    ModelDownloadCancelled,
    download_model,
    is_model_downloaded,
    model_path,
)


class _FakeTqdm:
    def __init__(self, total=None, desc=None, **_kwargs):
        self.total = total
        self.desc = desc
        self.n = 0

    def update(self, amount=1):
        self.n += amount
        return True


def _install_download_fakes(monkeypatch, snapshot_download):
    faster_whisper = ModuleType("faster_whisper")
    faster_whisper.__path__ = []
    faster_utils = ModuleType("faster_whisper.utils")
    faster_utils._MODELS = {"small": "Systran/faster-whisper-small"}
    hub = ModuleType("huggingface_hub")
    hub.HfApi = lambda: SimpleNamespace(
        model_info=lambda *_args, **_kwargs: SimpleNamespace(sha="resolved-revision")
    )
    hub.snapshot_download = snapshot_download
    tqdm = ModuleType("tqdm")
    tqdm.__path__ = []
    tqdm_auto = ModuleType("tqdm.auto")
    tqdm_auto.tqdm = _FakeTqdm
    monkeypatch.setitem(sys.modules, "faster_whisper", faster_whisper)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", faster_utils)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "tqdm", tqdm)
    monkeypatch.setitem(sys.modules, "tqdm.auto", tqdm_auto)


def test_download_publishes_only_complete_model_and_pins_default_revision(
    monkeypatch, tmp_path
):
    stale = tmp_path / ".small.download-interrupted"
    stale.mkdir()
    (stale / "model.bin").write_bytes(b"partial")
    calls = []

    def fake_snapshot_download(repo_id, **kwargs):
        calls.append((repo_id, kwargs))
        target = Path(kwargs["local_dir"])
        target.joinpath("config.json").write_text("{}", encoding="utf-8")
        target.joinpath("model.bin").write_bytes(b"model")
        progress = kwargs["tqdm_class"](total=10, desc="model.bin")
        progress.update(10)
        return str(target)

    _install_download_fakes(monkeypatch, fake_snapshot_download)
    updates = []
    destination = download_model(
        "small",
        root=tmp_path,
        progress=lambda current, total, name: updates.append((current, total, name)),
    )

    assert calls[0][0] == "Systran/faster-whisper-small"
    assert calls[0][1]["revision"] == "536b0662742c02347bc0e980a01041f333bce120"
    assert destination == model_path("small", tmp_path)
    assert is_model_downloaded("small", tmp_path)
    assert (destination / "model-revision.txt").read_text(encoding="ascii").strip() == calls[0][1]["revision"]
    assert updates == [(10, 10, "model.bin")]
    assert not stale.exists()
    assert not list(tmp_path.glob("*.download-*"))


def test_cancelled_download_leaves_no_usable_model_or_staging_directory(
    monkeypatch, tmp_path
):
    import threading

    cancel_event = threading.Event()

    def fake_snapshot_download(_repo_id, **kwargs):
        target = Path(kwargs["local_dir"])
        target.joinpath("config.json").write_text("{}", encoding="utf-8")
        target.joinpath("model.bin").write_bytes(b"partial")
        kwargs["tqdm_class"](total=1, desc="model.bin").update(1)
        return str(target)

    _install_download_fakes(monkeypatch, fake_snapshot_download)

    with pytest.raises(ModelDownloadCancelled):
        download_model(
            "small",
            root=tmp_path,
            progress=lambda *_args: cancel_event.set(),
            cancel_event=cancel_event,
        )

    assert not is_model_downloaded("small", tmp_path)
    assert not list(tmp_path.glob("*.download-*"))


def test_model_path_rejects_traversal_and_invalid_repository_names(tmp_path):
    for name in ("..", "../outside", "org/name/extra", "name with spaces"):
        with pytest.raises(ValueError):
            model_path(name, tmp_path)
