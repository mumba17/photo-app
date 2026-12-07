"""Read capture metadata. Uses exiftool (handles ARW, CR3, HEIC, video) and falls back to Pillow."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path

from .config import RAW_EXTS, VIDEO_EXTS

TAGS = [
    "DateTimeOriginal", "CreateDate", "SubSecTimeOriginal", "Make", "Model", "LensModel",
    "LensID", "ImageWidth", "ImageHeight", "ISO", "ExposureTime", "FNumber", "FocalLength",
]


class ExifTool:
    """One long-running exiftool process (-stay_open), so big imports stay fast."""

    def __init__(self, exe: str = "exiftool"):
        self.exe = shutil.which(exe) or (exe if Path(exe).exists() else None)
        self.proc = None
        self.lock = threading.Lock()

    @property
    def available(self) -> bool:
        return self.exe is not None

    def _start(self):
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.proc = subprocess.Popen(
            [self.exe, "-stay_open", "True", "-@", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=flags,
        )

    def run(self, *args: str) -> bytes:
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            cmd = "\n".join([*args, "-execute\n"]).encode("utf-8")
            self.proc.stdin.write(cmd)
            self.proc.stdin.flush()
            out = b""
            while not out.rstrip().endswith(b"{ready}"):
                chunk = self.proc.stdout.read1(65536)
                if not chunk:
                    break
                out += chunk
            return out.rstrip()[: -len(b"{ready}")]

    def read(self, path: Path) -> dict:
        out = self.run("-json", "-n", "-charset", "filename=utf8",
                       *[f"-{t}" for t in TAGS], str(path))
        data = json.loads(out.decode("utf-8", "replace") or "[{}]")
        return data[0] if data else {}

    def preview(self, path: Path) -> bytes | None:
        """Largest embedded JPEG in a RAW file."""
        for tag in ("-JpgFromRaw", "-PreviewImage", "-ThumbnailImage"):
            out = self.run("-b", tag, str(path))
            if out[:2] == b"\xff\xd8":
                return out
        return None

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.stdin.write(b"-stay_open\nFalse\n")
            self.proc.stdin.flush()
            self.proc.wait(timeout=5)


def _parse_time(s) -> datetime | None:
    if not s or not isinstance(s, str):
        return None
    s = s.strip()
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M:%S%z"):
        try:
            dt = datetime.strptime(s[:25], fmt)
            if dt.year < 1990:
                return None
            return dt.replace(tzinfo=None)
        except ValueError:
            continue
    return None


def _pillow(path: Path) -> dict:
    try:
        from PIL import Image
        with Image.open(path) as im:
            exif = im.getexif()
            sub = exif.get_ifd(0x8769)
            return {
                "DateTimeOriginal": sub.get(36867) or exif.get(306),
                "Make": exif.get(271), "Model": exif.get(272),
                "ImageWidth": im.width, "ImageHeight": im.height,
                "ISO": sub.get(34855), "FNumber": sub.get(33437),
                "ExposureTime": sub.get(33434), "FocalLength": sub.get(37386),
                "LensModel": sub.get(42036),
            }
    except Exception:
        return {}


def _clean(v):
    if isinstance(v, str):
        v = v.strip().strip("\x00")
        return v or None
    return v


def read_metadata(path: Path, et: ExifTool | None) -> dict:
    ext = path.suffix.lower()
    raw = et.read(path) if et and et.available else _pillow(path)
    dt = _parse_time(raw.get("DateTimeOriginal")) or _parse_time(raw.get("CreateDate"))
    source = "exif"
    if dt is None:
        dt = datetime.fromtimestamp(path.stat().st_mtime)
        source = "mtime"
    exp = raw.get("ExposureTime")
    if isinstance(exp, (int, float)) and exp:
        shutter = f"1/{round(1 / exp)}" if exp < 1 else f"{exp:g}s"
    else:
        shutter = _clean(str(exp)) if exp else None

    def num(k):
        v = raw.get(k)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    kind = "raw" if ext in RAW_EXTS else "video" if ext in VIDEO_EXTS else "image"
    return {
        "capture_time": dt.isoformat(timespec="seconds"),
        "time_source": source,
        "camera_make": _clean(raw.get("Make")),
        "camera_model": _clean(raw.get("Model")),
        "lens": _clean(raw.get("LensModel") or raw.get("LensID")),
        "width": int(num("ImageWidth") or 0) or None,
        "height": int(num("ImageHeight") or 0) or None,
        "iso": int(num("ISO") or 0) or None,
        "shutter": shutter,
        "aperture": num("FNumber"),
        "focal_length": num("FocalLength"),
        "kind": kind,
    }
