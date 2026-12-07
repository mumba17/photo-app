import os
import time
from pathlib import Path

import pytest
from PIL import Image

from photoapp import config
from photoapp.db import Library
from photoapp.importer import import_from, index_in_place, sha256_file
from photoapp.metadata import ExifTool
from photoapp.watchers import CardWatcher, DriveWatcher
from photoapp.web import shots_for_day


def make_jpeg(path: Path, when: str, color=(200, 50, 50), size=(64, 48)):
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color)
    exif = Image.Exif()
    exif[271] = "SONY"
    exif[272] = "ILCE-7CM2"
    exif.get_ifd(0x8769)[36867] = when
    im.save(path, "JPEG", exif=exif)
    return path


def make_raw(path: Path, payload: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


@pytest.fixture
def env(tmp_path):
    cfg = config.Config(library_root=tmp_path / "Library", index_roots=[], data_dir=tmp_path / "data")
    cfg.data_dir.mkdir()
    lib = Library(cfg.db_path)
    et = ExifTool("definitely-not-installed")  # Pillow fallback path
    return cfg, lib, et, tmp_path


def card(tmp_path, name="card"):
    root = tmp_path / name
    make_jpeg(root / "DCIM/100MSDCF/DSC00001.JPG", "2026:12:05 14:03:22")
    make_raw(root / "DCIM/100MSDCF/DSC00001.ARW", b"fake-raw-1" * 1000)
    make_jpeg(root / "DCIM/100MSDCF/DSC00002.JPG", "2026:12:06 09:00:00", color=(1, 2, 3))
    make_raw(root / "PRIVATE/M4ROOT/CLIP/C0001.MP4", b"video" * 500)
    (root / "DCIM/100MSDCF/._DSC00002.JPG").write_bytes(b"mac junk")
    return root


def snapshot(root: Path):
    return {p: (p.stat().st_size, p.stat().st_mtime, sha256_file(p)) for p in root.rglob("*") if p.is_file()}


def test_card_import_layout_and_source_untouched(env):
    cfg, lib, et, tmp = env
    root = card(tmp)
    before = snapshot(root)
    w = CardWatcher(cfg, lib, et, lambda *a: None, list_volumes=lambda: [root])
    [res] = w.poll_once()
    assert res.copied == 4 and res.failed == 0
    assert snapshot(root) == before, "source card must not change"
    lib_files = sorted(p.relative_to(cfg.library_root).as_posix() for p in cfg.library_root.rglob("*") if p.is_file())
    assert "2026/2026-12-05/DSC00001.JPG" in lib_files
    assert "2026/2026-12-06/DSC00002.JPG" in lib_files
    assert not any(f.endswith(".part") for f in lib_files)
    # copies are byte-identical
    assert sha256_file(cfg.library_root / "2026/2026-12-05/DSC00001.JPG") == before[root / "DCIM/100MSDCF/DSC00001.JPG"][2]


def test_card_reinsert_skips_duplicates(env):
    cfg, lib, et, tmp = env
    root = card(tmp)
    vols = [root]
    w = CardWatcher(cfg, lib, et, lambda *a: None, list_volumes=lambda: vols)
    w.poll_once()
    assert w.poll_once() == []          # still inserted: not imported twice
    vols.clear(); w.poll_once()          # removed
    make_jpeg(root / "DCIM/100MSDCF/DSC00003.JPG", "2026:12:06 10:00:00", color=(9, 9, 9))
    vols.append(root)
    [res] = w.poll_once()                # re-inserted with one new shot
    assert res.copied == 1 and res.skipped == 4


def test_same_name_different_content_gets_suffix(env):
    cfg, lib, et, tmp = env
    a = make_jpeg(tmp / "a/DSC00001.JPG", "2026:12:05 14:03:22", color=(1, 1, 1))
    b = make_jpeg(tmp / "b/DSC00001.JPG", "2026:12:05 18:00:00", color=(2, 2, 2))
    import_from(cfg, lib, et, a.parent, "t")
    import_from(cfg, lib, et, b.parent, "t")
    day = cfg.library_root / "2026/2026-12-05"
    assert sorted(p.name for p in day.iterdir()) == ["DSC00001.JPG", "DSC00001_1.JPG"]


def test_non_card_volume_ignored(env):
    cfg, lib, et, tmp = env
    usb = tmp / "usbstick"
    make_jpeg(usb / "holiday/x.jpg", "2026:01:01 00:00:00")
    w = CardWatcher(cfg, lib, et, lambda *a: None, list_volumes=lambda: [usb])
    assert w.poll_once() == []


def test_drive_waits_for_stable_files(env):
    cfg, lib, et, tmp = env
    folder = tmp / "GoogleDrive/Camera Uploads"
    make_jpeg(folder / "DSC01000.JPG", "2026:12:07 08:00:00")
    cfg.drive_folders = [folder]
    w = DriveWatcher(cfg, lib, et, lambda *a: None)
    [r1] = w.poll_once()
    assert r1.copied == 0                # first sighting: wait
    [r2] = w.poll_once()
    assert r2.copied == 1
    [r3] = w.poll_once()
    assert r3.copied == 0 and r3.skipped == 1


def test_drive_folder_missing_is_reported(env):
    cfg, lib, et, tmp = env
    cfg.drive_folders = [tmp / "G-not-mounted"]
    w = DriveWatcher(cfg, lib, et, lambda *a: None)
    assert w.poll_once() == []
    assert w.status["state"] == "waiting"


def test_index_in_place_does_not_touch_files_and_dedupes_import(env):
    cfg, lib, et, tmp = env
    existing = tmp / "Photos/South Korea/Originals"
    f = make_jpeg(existing / "IMG_7054.JPG", "2026:08:06 12:00:00")
    before = snapshot(tmp / "Photos")
    res = index_in_place(cfg, lib, et, tmp / "Photos")
    assert res.copied == 1
    assert snapshot(tmp / "Photos") == before
    # the same file arriving from a card is recognised and not copied again
    c = tmp / "card2/DCIM/100CANON"
    c.mkdir(parents=True)
    (c / "IMG_7054.JPG").write_bytes(f.read_bytes())
    r = import_from(cfg, lib, et, c, "card")
    assert r.copied == 0 and r.skipped == 1


def test_raw_jpeg_grouped_as_one_shot(env):
    cfg, lib, et, tmp = env
    root = card(tmp)
    # give the fake RAW the same capture time as its JPEG (no exiftool in tests -> mtime)
    t = time.mktime(time.strptime("2026-12-05 14:03:22", "%Y-%m-%d %H:%M:%S"))
    os.utime(root / "DCIM/100MSDCF/DSC00001.ARW", (t, t))
    import_from(cfg, lib, et, root / "DCIM", "t")
    shots = shots_for_day(lib, "2026-12-05")
    assert len(shots) == 1
    assert sorted(shots[0]["formats"]) == ["ARW", "JPG"]


def test_metadata_from_exif(env):
    cfg, lib, et, tmp = env
    root = card(tmp)
    import_from(cfg, lib, et, root / "DCIM", "t")
    row = lib.q("SELECT * FROM photos WHERE filename='DSC00002.JPG'")[0]
    assert row["capture_time"] == "2026-12-06T09:00:00"
    assert row["time_source"] == "exif"
    assert row["camera_model"] == "ILCE-7CM2"
    assert row["managed"] == 1
