"""Background watchers: memory cards / camera (USB mass storage) and Google Drive for desktop folders."""
from __future__ import annotations

import logging
import os
import string
import threading
import time
from pathlib import Path
from typing import Callable

from .config import Config
from .db import Library
from .importer import ImportResult, import_from
from .metadata import ExifTool

log = logging.getLogger(__name__)

# Where cameras put files. Sony puts video in PRIVATE/M4ROOT/CLIP.
CARD_SUBDIRS = ["DCIM", "PRIVATE/M4ROOT/CLIP"]


def removable_volumes() -> list[Path]:
    """Mounted removable drives (SD readers, cameras in Mass Storage mode) on Windows."""
    if os.name != "nt":
        return []
    import ctypes
    k32 = ctypes.windll.kernel32
    mask = k32.GetLogicalDrives()
    out = []
    for i, letter in enumerate(string.ascii_uppercase):
        if mask & (1 << i):
            root = f"{letter}:\\"
            if k32.GetDriveTypeW(root) == 2:  # DRIVE_REMOVABLE
                out.append(Path(root))
    return out


def is_camera_card(root: Path) -> bool:
    return (root / "DCIM").is_dir()


Notify = Callable[[str, str], None]


class CardWatcher(threading.Thread):
    """Polls for newly inserted cards; imports each one once per insertion."""

    def __init__(self, cfg: Config, lib: Library, et: ExifTool, notify: Notify,
                 list_volumes: Callable[[], list[Path]] = removable_volumes):
        super().__init__(daemon=True, name="card-watcher")
        self.cfg, self.lib, self.et, self.notify = cfg, lib, et, notify
        self.list_volumes = list_volumes
        self.handled: set[str] = set()
        self.stop_event = threading.Event()
        self.status: dict = {"state": "idle"}

    def poll_once(self) -> list[ImportResult]:
        results = []
        present = {str(v) for v in self.list_volumes()}
        self.handled &= present  # a removed card can be imported again next time
        for vol in sorted(present - self.handled):
            root = Path(vol)
            try:
                if not is_camera_card(root):
                    continue
            except OSError:
                continue  # drive not ready yet; try next poll
            self.handled.add(vol)
            results.append(self.import_card(root))
        return results

    def import_card(self, root: Path) -> ImportResult:
        self.notify("Card detected", f"Importing from {root}")
        total = ImportResult(source=f"card:{root}")
        for sub in CARD_SUBDIRS:
            d = root / sub
            if not d.is_dir():
                continue
            self.status = {"state": "importing", "source": str(root)}
            r = import_from(self.cfg, self.lib, self.et, d, total.source,
                            progress=lambda res, p: self.status.update(copied=res.copied, found=res.found))
            for k in ("found", "copied", "skipped", "failed"):
                setattr(total, k, getattr(total, k) + getattr(r, k))
            total.errors += r.errors
            total.new_paths += r.new_paths
        self.status = {"state": "idle", "last": _summary(total)}
        self.notify("Import finished", _summary(total))
        return total

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.poll_once()
            except Exception:
                log.exception("card watcher error")
            self.stop_event.wait(self.cfg.poll_seconds)


class DriveWatcher(threading.Thread):
    """Pulls new uploads from Google Drive for desktop folders.

    A file is imported only once its size and mtime were unchanged across two polls,
    so half-synced uploads are left alone.
    """

    def __init__(self, cfg: Config, lib: Library, et: ExifTool, notify: Notify, interval: float = 30.0):
        super().__init__(daemon=True, name="drive-watcher")
        self.cfg, self.lib, self.et, self.notify = cfg, lib, et, notify
        self.interval = interval
        self.last_seen: dict[str, tuple[int, float]] = {}
        self.stop_event = threading.Event()
        self.status: dict = {"state": "idle"}

    def _ready(self, p: Path) -> bool:
        try:
            st = p.stat()
        except OSError:
            return False
        sig = (st.st_size, st.st_mtime)
        prev = self.last_seen.get(str(p))
        self.last_seen[str(p)] = sig
        return prev == sig and st.st_size > 0

    def poll_once(self) -> list[ImportResult]:
        results = []
        for folder in self.cfg.drive_folders:
            if not folder.is_dir():
                self.status = {"state": "waiting", "detail": f"{folder} not available (is Google Drive running?)"}
                continue
            r = import_from(self.cfg, self.lib, self.et, folder, f"drive:{folder}", ready=self._ready)
            if r.copied or r.failed:
                self.notify("Google Drive import", _summary(r))
            results.append(r)
            self.status = {"state": "idle", "last": _summary(r)}
        return results

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.poll_once()
            except Exception:
                log.exception("drive watcher error")
            self.stop_event.wait(self.interval)


def _summary(r: ImportResult) -> str:
    s = f"{r.copied} new, {r.skipped} already in library"
    if r.failed:
        s += f", {r.failed} failed"
    return s
