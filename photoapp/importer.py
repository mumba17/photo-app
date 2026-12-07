"""Copy new photos from a card, camera or Drive folder into the library, and index existing folders in place.

Safety rules:
- Never deletes, moves or modifies anything at the source.
- Never overwrites a file in the library; name clashes get a _1, _2 suffix.
- Every copy is written to a .part file, verified by SHA-256, then renamed.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

from .config import Config
from .db import Library
from .metadata import ExifTool, read_metadata

log = logging.getLogger(__name__)

SKIP_DIRS = {"thumbs", "$recycle.bin", "system volume information", ".trashes", ".spotlight-v100",
             "lightroom catalog previews.lrdata", "lightroom catalog helper.lrdata", "interop"}
CHUNK = 4 * 1024 * 1024


@dataclass
class ImportResult:
    source: str
    found: int = 0
    copied: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    new_paths: list[Path] = field(default_factory=list)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def iter_media(root: Path, exts: set[str], exclude: Iterable[Path] = ()) -> Iterable[Path]:
    excl = {os.path.normcase(os.path.abspath(p)) for p in exclude}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d.lower() not in SKIP_DIRS and not d.startswith(".")
            and os.path.normcase(os.path.abspath(os.path.join(dirpath, d))) not in excl
        )
        for name in sorted(filenames):
            if name.startswith("._") or name.startswith("."):
                continue
            if os.path.splitext(name)[1].lower() in exts:
                yield Path(dirpath) / name


def _dest_for(cfg: Config, capture_time: str, filename: str) -> Path:
    dt = datetime.fromisoformat(capture_time)
    return cfg.library_root / f"{dt:%Y}" / f"{dt:%Y-%m-%d}" / filename


def _free_name(dest: Path) -> Path:
    if not dest.exists() and not dest.with_name(dest.name + ".part").exists():
        return dest
    i = 1
    while True:
        cand = dest.with_name(f"{dest.stem}_{i}{dest.suffix}")
        if not cand.exists() and not cand.with_name(cand.name + ".part").exists():
            return cand
        i += 1


def _copy_verified(src: Path, dest: Path, expected_sha: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        h = hashlib.sha256()
        with open(src, "rb") as fi, open(part, "xb") as fo:
            while chunk := fi.read(CHUNK):
                h.update(chunk)
                fo.write(chunk)
            fo.flush()
            os.fsync(fo.fileno())
        if h.hexdigest() != expected_sha:
            raise IOError(f"source changed while copying: {src}")
        if sha256_file(part) != expected_sha:
            raise IOError(f"verify failed after copy: {src}")
        shutil.copystat(src, part)
        if dest.exists():
            raise FileExistsError(dest)
        os.rename(part, dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _hash_cached(lib: Library, path: Path) -> tuple[str, os.stat_result]:
    st = path.stat()
    sha = lib.seen(str(path), st.st_size, st.st_mtime)
    if sha is None:
        sha = sha256_file(path)
        lib.mark_seen(str(path), st.st_size, st.st_mtime, sha)
    return sha, st


def _record(path: Path, sha: str, size: int, meta: dict, managed: int, source: str) -> dict:
    return {
        **meta,
        "sha256": sha, "path": str(path), "filename": path.name, "ext": path.suffix.lower(),
        "size": size, "managed": managed, "source": source,
        "shot_key": f"{meta['capture_time']}|{path.stem.upper()}",
    }


def import_from(cfg: Config, lib: Library, et: ExifTool | None, source_dir: Path, source: str,
                ready: Callable[[Path], bool] = lambda p: True,
                progress: Callable[[ImportResult, Path], None] | None = None) -> ImportResult:
    """Copy every media file under source_dir that the library doesn't have yet."""
    res = ImportResult(source=source)
    run_id = lib.start_run(source)
    try:
        for src in iter_media(source_dir, cfg.wanted_exts()):
            if not ready(src):
                continue
            res.found += 1
            try:
                sha, st = _hash_cached(lib, src)
                if lib.has_hash(sha):
                    res.skipped += 1
                    continue
                meta = read_metadata(src, et)
                dest = _free_name(_dest_for(cfg, meta["capture_time"], src.name))
                _copy_verified(src, dest, sha)
                lib.add_photo(_record(dest, sha, st.st_size, meta, 1, source))
                res.copied += 1
                res.new_paths.append(dest)
                log.info("imported %s -> %s", src, dest)
            except Exception as e:  # keep going; one bad file shouldn't stop the card
                res.failed += 1
                res.errors.append(f"{src}: {e}")
                log.exception("import failed for %s", src)
            if progress:
                progress(res, src)
    finally:
        lib.finish_run(run_id, found=res.found, copied=res.copied, skipped=res.skipped,
                       failed=res.failed, error="\n".join(res.errors[:20]) or None)
    return res


def index_in_place(cfg: Config, lib: Library, et: ExifTool | None, root: Path) -> ImportResult:
    """Add existing files to the index without touching them. Library folder is indexed as managed."""
    res = ImportResult(source=f"index:{root}")
    lib_root = os.path.normcase(os.path.abspath(cfg.library_root))
    for p in iter_media(root, cfg.wanted_exts()):
        res.found += 1
        try:
            if lib.has_path(str(p)):
                res.skipped += 1
                continue
            sha, st = _hash_cached(lib, p)
            meta = read_metadata(p, et)
            managed = int(os.path.normcase(os.path.abspath(p)).startswith(lib_root + os.sep))
            lib.add_photo(_record(p, sha, st.st_size, meta, managed, "index"))
            res.copied += 1
        except Exception as e:
            res.failed += 1
            res.errors.append(f"{p}: {e}")
    return res


def mark_missing(lib: Library) -> int:
    n = 0
    for r in lib.q("SELECT id, path, missing FROM photos"):
        gone = int(not os.path.exists(r["path"]))
        if gone != r["missing"]:
            lib.x("UPDATE photos SET missing=? WHERE id=?", (gone, r["id"]))
            n += 1
    return n
