"""Runtime checks used by the packaged ``--selftest`` command."""

from __future__ import annotations

import logging
import os

from .config import load_config
from .paths import config_path, log_dir, resource_dir
from .stt.model_download import is_model_downloaded, model_path


def run_selftest() -> int:
    directory = log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "selftest.log"
    logger = logging.getLogger("copilot.selftest")
    logger.setLevel(logging.INFO)
    for previous_handler in list(logger.handlers):
        logger.removeHandler(previous_handler)
        previous_handler.close()
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)

    failures: list[str] = []

    def check(name: str, action) -> None:
        try:
            detail = action()
        except Exception as error:
            message = f"FAIL {name}: {type(error).__name__}: {error}"
            failures.append(message)
            logger.exception(message)
        else:
            logger.info("PASS %s: %s", name, detail)

    def check_resources() -> str:
        config = load_config(config_path())
        prompts = resource_dir() / "prompts"
        required = (
            prompts / "meeting_copilot.md",
            prompts / "sales.md",
            prompts / "language_helper.md",
            prompts / "interview_practice.md",
            prompts / "notes.md",
        )
        missing = [str(path) for path in required if not path.is_file()]
        if missing:
            raise FileNotFoundError(", ".join(missing))
        return f"config valid; {len(required)} bundled prompts; default model={config.stt.local.model}"

    def check_imports() -> str:
        import anthropic  # noqa: F401
        import ctranslate2  # noqa: F401
        import faster_whisper  # noqa: F401
        import keyring  # noqa: F401
        import PySide6.QtWidgets  # noqa: F401
        import pyaudiowpatch  # noqa: F401
        import webrtcvad  # noqa: F401
        import websockets  # noqa: F401
        from .ui import app  # noqa: F401

        return "Anthropic, CTranslate2, faster-whisper, keyring, audio, VAD and websockets imported"

    def check_keyring() -> str:
        import keyring

        if os.name == "nt":
            from keyring.backends.Windows import WinVaultKeyring

            backend = keyring.get_keyring()
            if not isinstance(backend, WinVaultKeyring):
                raise RuntimeError(
                    f"Expected Windows Credential Manager, got {type(backend).__name__}"
                )
            keyring.get_password("MeetingCopilot", "selftest-access")
            return "Windows Credential Manager can be accessed"
        return f"keyring backend available: {type(keyring.get_keyring()).__name__}"

    def check_audio() -> str:
        from .audio.devices import PyAudioWPatchAdapter

        adapter = PyAudioWPatchAdapter()
        try:
            devices = adapter.enumerate_loopback()
        finally:
            adapter.close()
        return f"listed {len(devices)} loopback audio device(s)"

    def check_vad() -> str:
        from .vad import WebRtcSpeechClassifier

        WebRtcSpeechClassifier()
        return "WebRTC VAD initialized"

    def check_slim_bundle() -> str:
        import importlib.util
        import sys

        import numpy as np
        from faster_whisper.feature_extractor import FeatureExtractor

        FeatureExtractor()(np.zeros(16000, dtype=np.float32))
        if getattr(sys, "frozen", False):
            if getattr(sys.modules.get("av"), "__file__", None):
                raise RuntimeError("The real av package was bundled")
            if importlib.util.find_spec("onnxruntime") is not None:
                raise RuntimeError("onnxruntime was bundled")
        return "Whisper features work without the removed packages"

    def check_model() -> str:
        from faster_whisper import WhisperModel

        config = load_config(config_path())
        name = config.stt.local.model
        if not is_model_downloaded(name):
            logger.info("SKIP Whisper load: model %s has not been downloaded", name)
            return f"{name} not downloaded; load check skipped"
        WhisperModel(
            str(model_path(name)),
            device="cpu",
            compute_type=config.stt.local.compute_type,
            cpu_threads=config.stt.local.cpu_threads,
            local_files_only=True,
        )
        return f"{name} loaded from the local model directory"

    logger.info("Meeting Copilot self-test started")
    check("bundled resources", check_resources)
    check("runtime imports", check_imports)
    check("audio device listing", check_audio)
    check("VAD", check_vad)
    check("slim bundle", check_slim_bundle)
    check("Credential Manager", check_keyring)
    check("Whisper model", check_model)
    logger.info("Self-test finished with %d failure(s)", len(failures))
    handler.close()
    logger.handlers.clear()
    return 1 if failures else 0
