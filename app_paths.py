"""Per-user paths for files the app writes, and the path to its bundled resources."""

from __future__ import annotations

import sys
from pathlib import Path

from platformdirs import PlatformDirs

_APP_NAME = "BatteryOptimizer"
_dirs = PlatformDirs(appname=_APP_NAME, appauthor=False)


def config_dir() -> Path:
    path = Path(_dirs.user_config_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def output_dir() -> Path:
    path = Path(_dirs.user_documents_dir) / f"{_APP_NAME} Output"
    path.mkdir(parents=True, exist_ok=True)
    return path


def bundle_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass is not None:
        return Path(meipass)
    return Path(__file__).resolve().parent
