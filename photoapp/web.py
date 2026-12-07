"""Local web UI at http://localhost:<port>. Read-only browsing for now; culling plugs in here next."""
from __future__ import annotations

import json
import logging
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import thumbs

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


def make_server(app) -> ThreadingHTTPServer:
    lib, cfg, et = app.lib, app.cfg, app.et

    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _send(self, code, body: bytes, ctype: str, cache: bool = False):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if cache:
                self.send_header("Cache-Control", "max-age=31536000, immutable")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self):
            u = urlparse(self.path)
            qs = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/":
                    return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
                if u.path == "/api/days":
                    rows = lib.q("""SELECT substr(capture_time,1,10) AS day, COUNT(DISTINCT shot_key) AS shots
                                    FROM photos WHERE missing=0 GROUP BY day ORDER BY day DESC""")
                    return self._json([dict(r) for r in rows])
                if u.path == "/api/shots":
                    return self._json(shots_for_day(lib, qs.get("day", "")))
                if u.path == "/api/status":
                    return self._json(app.status())
                m = re.fullmatch(r"/(thumb|preview)/(\d+)", u.path)
                if m:
                    row = lib.q("SELECT * FROM photos WHERE id=?", (int(m[2]),))
                    if not row:
                        return self._send(404, b"", "text/plain")
                    data = thumbs.render(row[0], m[1], cfg.thumb_dir, et)
                    if data is None:
                        return self._send(404, b"", "text/plain")
                    return self._send(200, data, "image/jpeg", cache=True)
                self._send(404, b"not found", "text/plain")
            except BrokenPipeError:
                pass
            except Exception as e:
                log.exception("request failed")
                self._send(500, str(e).encode(), "text/plain")

        def do_POST(self):
            u = urlparse(self.path)
            if u.path == "/api/import-now":
                app.trigger_scan()
                return self._json({"ok": True})
            self._send(404, b"", "text/plain")

    return ThreadingHTTPServer(("127.0.0.1", cfg.port), H)


def shots_for_day(lib, day: str) -> list[dict]:
    """One entry per shot; RAW preferred as the cover, JPEG/other files listed as siblings."""
    rows = lib.q("""SELECT id, filename, kind, ext, capture_time, camera_model, lens, iso, shutter,
                           aperture, focal_length, shot_key, path, rating, flag, managed
                    FROM photos WHERE missing=0 AND capture_time LIKE ? ORDER BY capture_time, filename""",
                 (day + "%",))
    shots: dict[str, dict] = {}
    for r in rows:
        d = dict(r)
        s = shots.setdefault(d["shot_key"], {"files": []})
        s["files"].append(d)
    out = []
    for s in shots.values():
        files = sorted(s["files"], key=lambda f: {"raw": 0, "image": 1, "video": 2}[f["kind"]])
        cover = next((f for f in files if f["kind"] == "image"), files[0])  # JPEG renders fastest
        out.append({**cover, "cover_id": cover["id"],
                    "formats": [f["ext"].lstrip(".").upper() for f in files], "files": files})
    return out
