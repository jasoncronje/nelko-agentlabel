"""Where templates, icons, fonts and output live.

A *workspace* is the folder the tool is run in (or --dir / NELKO_AGENTLABEL_DIR). Its `templates/`
folder is searched first, then the per-user folder, then the templates built into the package.
Rendered labels go to `<workspace>/output/`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP = "nelko-agentlabel"
DATA = Path(__file__).resolve().parent / "data"


def workspace(explicit: str | None = None) -> Path:
    return Path(explicit or os.environ.get("NELKO_AGENTLABEL_DIR") or os.getcwd()).expanduser().resolve()


def user_dir() -> Path:
    """Per-user folder: templates for every workspace, the job lock, the job journal, the saved PM220."""
    if os.environ.get("NELKO_AGENTLABEL_HOME"):
        return Path(os.environ["NELKO_AGENTLABEL_HOME"]).expanduser().resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP


def template_dirs(ws: Path) -> list[tuple[str, Path]]:
    """Search order, most specific first."""
    return [("workspace", ws / "templates"), ("user", user_dir() / "templates"), ("builtin", DATA / "templates")]


def icon_dirs(ws: Path) -> list[tuple[str, Path]]:
    return [(source, path / "icons") for source, path in template_dirs(ws)]
