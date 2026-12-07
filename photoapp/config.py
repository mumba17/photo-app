"""Settings, loaded from config.toml next to the app or from %LOCALAPPDATA%\\PhotoApp."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

RAW_EXTS = {".arw", ".cr3", ".cr2", ".nef", ".raf", ".dng", ".orf", ".rw2"}
IMAGE_EXTS = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".mts", ".m2ts"}
MEDIA_EXTS = RAW_EXTS | IMAGE_EXTS | VIDEO_EXTS


def app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share")
    return Path(base) / "PhotoApp"


@dataclass
class Config:
    library_root: Path = Path(r"X:\Media\Photos\Library")
    # Folders indexed in place, never moved or renamed (existing catalogs live here).
    index_roots: list[Path] = field(default_factory=lambda: [Path(r"X:\Media\Photos")])
    # Google Drive for desktop folders to pull new uploads from.
    drive_folders: list[Path] = field(default_factory=list)
    import_videos: bool = True
    data_dir: Path = field(default_factory=app_data_dir)
    exiftool: str = "exiftool"
    port: int = 8765
    poll_seconds: float = 3.0

    @property
    def db_path(self) -> Path:
        return self.data_dir / "library.sqlite"

    @property
    def thumb_dir(self) -> Path:
        return self.data_dir / "thumbs"

    def wanted_exts(self) -> set[str]:
        return MEDIA_EXTS if self.import_videos else RAW_EXTS | IMAGE_EXTS


def load(path: Path | None = None) -> Config:
    candidates = [path] if path else [
        Path.cwd() / "config.toml",
        app_data_dir() / "config.toml",
    ]
    cfg = Config()
    for p in candidates:
        if p and p.exists():
            data = tomllib.loads(p.read_text(encoding="utf-8"))
            for key, val in data.items():
                if not hasattr(cfg, key):
                    raise ValueError(f"Unknown config key in {p}: {key}")
                cur = getattr(cfg, key)
                if isinstance(cur, Path):
                    val = Path(val)
                elif isinstance(cur, list):
                    val = [Path(v) for v in val]
                setattr(cfg, key, val)
            break
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return cfg
