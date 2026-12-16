"""Stable resource and writable-data locations for source and frozen runs."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


FROZEN = getattr(sys, "frozen", False)


def resource_dir() -> Path:
    if FROZEN:
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[2]


def user_dir() -> Path:
    if not FROZEN:
        return resource_dir()
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "MeetingCopilot"


def log_dir() -> Path:
    if not FROZEN:
        return resource_dir() / "logs"
    local_appdata = os.environ.get("LOCALAPPDATA")
    base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
    return base / "MeetingCopilot" / "logs"


def model_dir() -> Path:
    if not FROZEN:
        hub_cache = os.environ.get("HF_HUB_CACHE") or os.environ.get(
            "HUGGINGFACE_HUB_CACHE"
        )
        if hub_cache:
            return Path(hub_cache)
        hf_home = Path(
            os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")
        )
        return hf_home / "hub"
    local_appdata = os.environ.get("LOCALAPPDATA")
    base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
    return base / "MeetingCopilot" / "models"


def config_path() -> Path:
    if FROZEN:
        ensure_user_data()
    return user_dir() / "config.toml"


def ensure_user_data() -> None:
    """Copy bundled defaults once without replacing any user-owned files."""
    destination = user_dir()
    destination.mkdir(parents=True, exist_ok=True)

    source_config = resource_dir() / "config.toml"
    target_config = destination / "config.toml"
    if not target_config.exists() and source_config.is_file():
        shutil.copy2(source_config, target_config)

    source_prompts = resource_dir() / "prompts"
    target_prompts = destination / "prompts"
    if source_prompts.is_dir():
        target_prompts.mkdir(parents=True, exist_ok=True)
        for source_prompt in source_prompts.glob("*.md"):
            target_prompt = target_prompts / source_prompt.name
            if not target_prompt.exists():
                shutil.copy2(source_prompt, target_prompt)
