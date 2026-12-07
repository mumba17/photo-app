"""Entry point.

  python -m photoapp run              background app: card + Drive watchers, web UI, tray icon
  python -m photoapp index            index existing folders in place (read-only)
  python -m photoapp import <folder>  one-off import from a folder
  python -m photoapp stats            library counts
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import threading
import webbrowser
from pathlib import Path

from . import config
from .db import Library
from .importer import import_from, index_in_place, mark_missing
from .metadata import ExifTool
from .watchers import CardWatcher, DriveWatcher

log = logging.getLogger("photoapp")


class App:
    def __init__(self, cfg: config.Config):
        self.cfg = cfg
        self.lib = Library(cfg.db_path)
        self.et = ExifTool(cfg.exiftool)
        self.tray = None
        self.cards = CardWatcher(cfg, self.lib, self.et, self.notify)
        self.drive = DriveWatcher(cfg, self.lib, self.et, self.notify)
        self._last_count = -1
        if not self.et.available:
            log.warning("exiftool not found: RAW metadata and previews will be limited. Run scripts\\setup.ps1")

    def notify(self, title: str, msg: str):
        log.info("%s: %s", title, msg)
        if self.tray is not None:
            try:
                self.tray.notify(msg, title)
            except Exception:
                pass

    def status(self) -> dict:
        n = self.lib.q("SELECT COUNT(*) c FROM photos WHERE missing=0")[0]["c"]
        changed = n != self._last_count
        self._last_count = n
        lines = [f"{n} files in library"]
        c, d = self.cards.status, self.drive.status
        if c.get("state") == "importing":
            lines.append(f"Importing {c.get('source')}: {c.get('copied', 0)} copied of {c.get('found', 0)} checked")
        elif c.get("last"):
            lines.append(f"Last card: {c['last']}")
        if not self.cfg.drive_folders:
            lines.append("Google Drive: no folder set")
        elif d.get("detail"):
            lines.append(f"Google Drive: {d['detail']}")
        elif d.get("last"):
            lines.append(f"Google Drive: {d['last']}")
        if not self.et.available:
            lines.append("exiftool missing: RAW previews off")
        return {"lines": lines, "changed": changed}

    def trigger_scan(self):
        threading.Thread(target=lambda: (self.cards.handled.clear(), self.drive.poll_once()),
                         daemon=True).start()

    def run(self, open_browser: bool = True, tray: bool = True):
        from .web import make_server
        mark_missing(self.lib)
        self.cards.start()
        self.drive.start()
        srv = make_server(self)
        threading.Thread(target=srv.serve_forever, daemon=True, name="web").start()
        url = f"http://localhost:{self.cfg.port}"
        log.info("Photo library at %s", url)
        if open_browser:
            webbrowser.open(url)
        if tray and _start_tray(self, url):
            return
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass


def _start_tray(app: App, url: str) -> bool:
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    dr.rounded_rectangle((4, 14, 60, 54), 8, fill=(217, 164, 65))
    dr.ellipse((20, 22, 44, 46), fill=(20, 20, 20))
    dr.rectangle((22, 8, 40, 16), fill=(217, 164, 65))
    icon = pystray.Icon("photoapp", img, "Photo Library", menu=pystray.Menu(
        pystray.MenuItem("Open library", lambda: webbrowser.open(url), default=True),
        pystray.MenuItem("Check for new photos", lambda: app.trigger_scan()),
        pystray.MenuItem("Quit", lambda i: i.stop()),
    ))
    app.tray = icon
    icon.run()
    return True


def _setup_logging(cfg: config.Config, verbose: bool):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh = logging.handlers.RotatingFileHandler(cfg.data_dir / "photoapp.log", maxBytes=2_000_000,
                                              backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stderr:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="photoapp")
    ap.add_argument("--config", type=Path)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--no-browser", action="store_true")
    r.add_argument("--no-tray", action="store_true")
    sub.add_parser("index")
    i = sub.add_parser("import")
    i.add_argument("folder", type=Path)
    sub.add_parser("stats")
    a = ap.parse_args(argv)

    cfg = config.load(a.config)
    _setup_logging(cfg, a.verbose)
    app = App(cfg)

    if a.cmd == "run":
        app.run(open_browser=not a.no_browser, tray=not a.no_tray)
    elif a.cmd == "index":
        for root in [*cfg.index_roots, cfg.library_root]:
            if root.is_dir():
                res = index_in_place(cfg, app.lib, app.et, root)
                print(f"{root}: {res.copied} indexed, {res.skipped} already known, {res.failed} failed")
                for e in res.errors[:10]:
                    print("  ", e)
        print(f"{mark_missing(app.lib)} files changed missing-state")
    elif a.cmd == "import":
        res = import_from(cfg, app.lib, app.et, a.folder, f"manual:{a.folder}")
        print(f"{res.copied} copied, {res.skipped} already in library, {res.failed} failed")
        for e in res.errors[:10]:
            print("  ", e)
    elif a.cmd == "stats":
        for row in app.lib.q("""SELECT kind, managed, COUNT(*) n, SUM(size)/1e9 gb FROM photos
                                WHERE missing=0 GROUP BY kind, managed"""):
            where = "library" if row["managed"] else "indexed in place"
            print(f"{row['kind']:6} {where:17} {row['n']:6} files {row['gb']:.1f} GB")
    app.et.close()


if __name__ == "__main__":
    main()
