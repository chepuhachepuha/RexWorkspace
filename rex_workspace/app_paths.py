"""Per-user data locations shared by Workspace and the embedded tools."""

import os
import sys
from pathlib import Path


def user_data_dir(app_name: str) -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / app_name


_data_override = os.environ.get("REX_WORKSPACE_DATA_DIR")
APP_DIR = Path(_data_override) if _data_override else user_data_dir("Rex Workspace")


def articles_data_dir() -> Path:
    override = os.environ.get("REX_WORKSPACE_ARTICLES_DIR")
    return Path(override) if override else APP_DIR / "RexArticles"
