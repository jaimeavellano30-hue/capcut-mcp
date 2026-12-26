"""Locating the CapCut drafts folder."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ENV_VAR = "CAPCUT_DRAFTS_DIR"


def default_candidates() -> list[Path]:
    """Where CapCut desktop keeps drafts by default, most likely first."""
    home = Path.home()
    candidates: list[Path] = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else home / "AppData" / "Local"
        candidates.append(base / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft")
    elif sys.platform == "darwin":
        candidates.append(home / "Movies" / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft")
        candidates.append(
            home / "Library" / "Containers" / "com.lemon.lvoverseas" / "Data" / "Movies"
            / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft"
        )
    return candidates


def resolve_drafts_dir() -> Path:
    """Return the drafts folder, or raise with a message that says how to fix it."""
    configured = os.environ.get(ENV_VAR)
    if configured:
        path = Path(os.path.expandvars(os.path.expanduser(configured)))
        if not path.is_dir():
            raise FileNotFoundError(
                f"{ENV_VAR} is set to '{path}', but that folder does not exist. "
                "In CapCut open Settings > Drafts location (or Global settings > Draft location) "
                "and copy the path shown there."
            )
        return path

    candidates = default_candidates()
    for path in candidates:
        if path.is_dir():
            return path

    tried = "\n".join(f"  - {p}" for p in candidates) or "  (no default location for this OS)"
    raise FileNotFoundError(
        "Could not find the CapCut drafts folder. Tried:\n"
        f"{tried}\n"
        f"Set the {ENV_VAR} environment variable to the folder shown in CapCut under "
        "Settings > Drafts location."
    )


def backups_dir() -> Path:
    """Backups go outside the drafts folder so they never show up as drafts in CapCut."""
    path = Path(os.environ.get("CAPCUT_MCP_BACKUP_DIR", Path.home() / ".capcut-mcp" / "backups"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def previews_dir() -> Path:
    """Preview images and videos, kept outside the drafts folder."""
    path = Path(os.environ.get("CAPCUT_MCP_PREVIEW_DIR", Path.home() / ".capcut-mcp" / "previews"))
    path.mkdir(parents=True, exist_ok=True)
    return path
