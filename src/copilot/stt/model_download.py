"""Atomic, revision-pinned downloads for local faster-whisper models."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable


PINNED_REVISIONS = {
    "small": "536b0662742c02347bc0e980a01041f333bce120",
}


class ModelDownloadCancelled(Exception):
    """The user cancelled a local model download."""


def model_path(model_name: str, root: str | Path | None = None) -> Path:
    parts = model_name.split("/")
    if (
        len(parts) > 2
        or any(part in {"", ".", ".."} for part in parts)
        or not re.fullmatch(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)?", model_name)
    ):
        raise ValueError(f"Invalid Whisper model name: {model_name!r}")
    folder_name = model_name.replace("/", "--")
    base = Path(root) if root is not None else _default_model_root()
    return base / folder_name


def is_model_downloaded(model_name: str, root: str | Path | None = None) -> bool:
    directory = model_path(model_name, root)
    return (directory / "config.json").is_file() and (directory / "model.bin").is_file()


def download_model(
    model_name: str,
    *,
    root: str | Path | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Download a model to a staging directory and publish it only when complete."""
    from faster_whisper.utils import _MODELS
    from huggingface_hub import HfApi, snapshot_download
    from tqdm.auto import tqdm

    destination = model_path(model_name, root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if is_model_downloaded(model_name, root):
        return destination
    if cancel_event is not None and cancel_event.is_set():
        raise ModelDownloadCancelled()
    for stale_download in destination.parent.glob(
        f".{destination.name}.download-*"
    ):
        if stale_download.is_dir():
            shutil.rmtree(stale_download)

    repo_id = _MODELS.get(model_name, model_name)
    if "/" not in repo_id:
        raise ValueError(f"Unsupported Whisper model name: {model_name!r}")
    revision = PINNED_REVISIONS.get(model_name)
    if revision is None:
        revision = HfApi().model_info(repo_id, revision="main").sha
    staging = Path(
        tempfile.mkdtemp(prefix=f".{destination.name}.download-", dir=destination.parent)
    )

    class ProgressTqdm(tqdm):
        def update(self, n=1):
            if cancel_event is not None and cancel_event.is_set():
                raise ModelDownloadCancelled()
            result = super().update(n)
            if progress is not None:
                progress(
                    int(self.n),
                    int(self.total or 0),
                    str(self.desc or "Downloading model files"),
                )
            return result

    try:
        snapshot_download(
            repo_id,
            revision=revision,
            local_dir=str(staging),
            allow_patterns=[
                "config.json",
                "preprocessor_config.json",
                "model.bin",
                "tokenizer.json",
                "vocabulary.*",
            ],
            tqdm_class=ProgressTqdm,
        )
        if cancel_event is not None and cancel_event.is_set():
            raise ModelDownloadCancelled()
        if not (staging / "config.json").is_file() or not (staging / "model.bin").is_file():
            raise RuntimeError("The downloaded Whisper model is incomplete.")
        (staging / "model-revision.txt").write_text(
            f"{revision}\n", encoding="ascii"
        )
        if destination.exists():
            backup = destination.with_name(
                f"{destination.name}.incomplete-{int(time.time())}"
            )
            destination.replace(backup)
        staging.replace(destination)
        return destination
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise


def _default_model_root() -> Path:
    from ..paths import model_dir

    return model_dir()
