"""Configuration loading for Antigravity Limit Notifier."""

from __future__ import annotations

import json
import os
import platform
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def default_config_path() -> Path:
    """Return the platform-appropriate config file path."""
    if platform.system() == "Windows":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "antigravity-limit-notifier" / "config.json"


def default_log_dir() -> Path:
    """Return the platform-appropriate log directory path."""
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library" / "Logs" / "antigravity-limit-notifier"
    if system == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "antigravity-limit-notifier" / "logs"
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return base / "antigravity-limit-notifier"


DEFAULT_TOLERANCE_PERCENT = 5.0


@dataclass(frozen=True)
class Config:
    """Runtime configuration with safe zero-config defaults."""

    agy_bin: str | None = None
    tolerance_percent: float = DEFAULT_TOLERANCE_PERCENT
    timeout_seconds: int = 30
    sound: str | None = "default"
    include_buckets: tuple[str, ...] = field(default_factory=tuple)
    exclude_buckets: tuple[str, ...] = field(default_factory=tuple)
    notify_on_error: bool = False
    notify_mode: str = "smart"
    realert_drop_percent: float = 0.5
    state_file: str | None = None

    @classmethod
    def load(cls, path: Path | None = None) -> Config:
        """Load configuration from JSON if present, otherwise return defaults."""
        cfg_path = path or default_config_path()
        if not cfg_path.is_file():
            return cls()

        raw: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
        return cls(
            agy_bin=raw.get("agy_bin"),
            tolerance_percent=float(raw.get("tolerance_percent", DEFAULT_TOLERANCE_PERCENT)),
            timeout_seconds=int(raw.get("timeout_seconds", 30)),
            sound=raw.get("sound", "default"),
            include_buckets=tuple(raw.get("include_buckets", ())),
            exclude_buckets=tuple(raw.get("exclude_buckets", ())),
            notify_on_error=bool(raw.get("notify_on_error", False)),
            notify_mode=str(raw.get("notify_mode", "smart")),
            realert_drop_percent=float(raw.get("realert_drop_percent", 0.5)),
            state_file=raw.get("state_file"),
        )
