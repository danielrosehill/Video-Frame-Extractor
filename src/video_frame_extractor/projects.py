"""App settings and projects (no Qt).

Settings: $XDG_CONFIG_HOME/video-frame-extractor/settings.json (see recent.config_dir), keys:
  base_folder  root for all projects (default ~/Pictures/Video-Frame-Extractor)
  project      absolute path of the active project folder, "" for none
  overlay      evidence caption on saved frames (bool)

A project is a folder under the base folder holding project.json:
  {"name", "created" (ISO UTC), "tool_version", "last_clip" (abs path or "")}.
Frames saved while a project is active go to <project>/<clip stem>/<mode>/ (manual saves in manual/).
Projects are auto-created on first use; deleting one is left to the file manager for now.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, recent

PROJECT_FILE = "project.json"


def default_base() -> Path:
    return Path.home() / "Pictures" / "Video-Frame-Extractor"


@dataclass
class Settings:
    base_folder: str = ""
    project: str = ""
    overlay: bool = False

    @property
    def base(self) -> Path:
        return Path(self.base_folder) if self.base_folder else default_base()


def _settings_file() -> Path:
    return recent.config_dir() / "settings.json"


def load_settings() -> Settings:
    try:
        data = json.loads(_settings_file().read_text())
    except (OSError, ValueError):
        return Settings()
    known = {k: v for k, v in data.items() if k in Settings.__dataclass_fields__}
    return Settings(**known)


def save_settings(s: Settings) -> None:
    p = _settings_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(s), indent=2))
    tmp.replace(p)


def folder_name(name: str) -> str:
    """A safe folder name from a project name: path separators and control characters removed,
    whitespace runs turned into single hyphens. 'Flat 3 / inspection' -> 'Flat-3-inspection'."""
    name = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", " ", name).strip().strip(".")
    return re.sub(r"\s+", "-", name)


def create(base: Path, name: str) -> Path:
    """Create (or reuse) the project folder for `name` under `base` and return it."""
    folder = folder_name(name)
    if not folder:
        raise ValueError("project name is empty")
    path = base / folder
    path.mkdir(parents=True, exist_ok=True)
    meta = path / PROJECT_FILE
    if not meta.exists():
        meta.write_text(json.dumps({
            "name": name.strip(),
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tool_version": __version__,
            "last_clip": "",
        }, indent=2))
    return path


def is_project(path: Path) -> bool:
    return (path / PROJECT_FILE).is_file()


def read(path: Path) -> dict:
    try:
        return json.loads((path / PROJECT_FILE).read_text())
    except (OSError, ValueError):
        return {"name": path.name, "last_clip": ""}


def name(path: Path) -> str:
    return read(path).get("name") or path.name


def list_projects(base: Path) -> list[Path]:
    """Projects under `base`, most recently modified first."""
    if not base.is_dir():
        return []
    found = [p for p in base.iterdir() if p.is_dir() and is_project(p)]
    return sorted(found, key=lambda p: (p / PROJECT_FILE).stat().st_mtime, reverse=True)


def set_last_clip(path: Path, clip: Path) -> None:
    data = read(path)
    data["last_clip"] = str(clip)
    (path / PROJECT_FILE).write_text(json.dumps(data, indent=2))


def output_dir(project: Path, clip: Path, mode: str) -> Path:
    return project / clip.stem / mode
