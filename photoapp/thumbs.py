"""Cached JPEG thumbnails and previews. RAW files use their embedded camera JPEG."""
from __future__ import annotations

import io
import threading
from pathlib import Path

from PIL import Image, ImageOps

from .metadata import ExifTool

SIZES = {"thumb": 400, "preview": 2048}
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _orientation(et: ExifTool, path: Path) -> int:
    try:
        out = et.run("-s3", "-n", "-Orientation", str(path)).strip()
        return int(out or 1)
    except Exception:
        return 1


_ROTATE = {3: Image.Transpose.ROTATE_180, 6: Image.Transpose.ROTATE_270, 8: Image.Transpose.ROTATE_90}


def render(row, size: str, cache_dir: Path, et: ExifTool) -> bytes | None:
    if row["kind"] == "video":
        return None
    px = SIZES[size]
    out = cache_dir / size / row["sha256"][:2] / f"{row['sha256']}.jpg"
    if out.exists():
        return out.read_bytes()
    with _locks_guard:
        lock = _locks.setdefault(row["sha256"] + size, threading.Lock())
    with lock:
        if out.exists():
            return out.read_bytes()
        src = Path(row["path"])
        if row["kind"] == "raw":
            if not et.available:
                return None
            data = et.preview(src)
            if not data:
                return None
            im = Image.open(io.BytesIO(data))
            if im.getexif().get(0x0112, 1) != 1:
                im = ImageOps.exif_transpose(im)
            else:
                rot = _ROTATE.get(_orientation(et, src))
                if rot:
                    im = im.transpose(rot)
        else:
            im = ImageOps.exif_transpose(Image.open(src))
        im = im.convert("RGB")
        im.thumbnail((px, px), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(buf.getvalue())
        return buf.getvalue()
