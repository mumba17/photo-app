"""SQLite library index. One row per file; RAW+JPEG of the same shot share a shot_key."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
    id            INTEGER PRIMARY KEY,
    sha256        TEXT NOT NULL,
    path          TEXT NOT NULL UNIQUE,
    filename      TEXT NOT NULL,
    ext           TEXT NOT NULL,
    kind          TEXT NOT NULL,              -- raw | image | video
    size          INTEGER NOT NULL,
    capture_time  TEXT,                       -- ISO local time from EXIF, else file mtime
    time_source   TEXT,                       -- exif | mtime
    camera_make   TEXT,
    camera_model  TEXT,
    lens          TEXT,
    width         INTEGER,
    height        INTEGER,
    iso           INTEGER,
    shutter       TEXT,
    aperture      REAL,
    focal_length  REAL,
    shot_key      TEXT,                       -- capture_time + base filename; groups RAW+JPEG
    managed       INTEGER NOT NULL DEFAULT 0, -- 1 = copied into library by us, 0 = indexed in place
    source        TEXT,                       -- card:E:\\ | drive:<folder> | index
    imported_at   TEXT NOT NULL DEFAULT (datetime('now')),
    missing       INTEGER NOT NULL DEFAULT 0,
    -- culling (later module)
    rating        INTEGER NOT NULL DEFAULT 0, -- 0..5
    flag          INTEGER NOT NULL DEFAULT 0, -- -1 reject, 0 none, 1 pick
    color_label   TEXT,
    keywords      TEXT
);
CREATE INDEX IF NOT EXISTS photos_sha ON photos(sha256);
CREATE INDEX IF NOT EXISTS photos_time ON photos(capture_time);
CREATE INDEX IF NOT EXISTS photos_shot ON photos(shot_key);

-- editing (later module): non-destructive edit stacks per photo
CREATE TABLE IF NOT EXISTS edits (
    id         INTEGER PRIMARY KEY,
    photo_id   INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    engine     TEXT NOT NULL,
    params     TEXT NOT NULL,                 -- JSON
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS import_runs (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    started_at  TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    found       INTEGER DEFAULT 0,
    copied      INTEGER DEFAULT 0,
    skipped     INTEGER DEFAULT 0,
    failed      INTEGER DEFAULT 0,
    error       TEXT
);

-- seen source files, so re-scanning a card or Drive folder is cheap
CREATE TABLE IF NOT EXISTS seen_sources (
    source_path TEXT PRIMARY KEY,
    size        INTEGER NOT NULL,
    mtime       REAL NOT NULL,
    sha256      TEXT NOT NULL
);
"""

PHOTO_COLS = (
    "sha256 path filename ext kind size capture_time time_source camera_make camera_model "
    "lens width height iso shutter aperture focal_length shot_key managed source"
).split()


class Library:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.lock = threading.RLock()

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def x(self, sql: str, args=()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, args)

    def has_hash(self, sha: str) -> bool:
        return bool(self.q("SELECT 1 FROM photos WHERE sha256=? LIMIT 1", (sha,)))

    def has_path(self, path: str) -> bool:
        return bool(self.q("SELECT 1 FROM photos WHERE path=? LIMIT 1", (path,)))

    def add_photo(self, rec: dict) -> int:
        cols = [c for c in PHOTO_COLS if c in rec]
        sql = (f"INSERT INTO photos ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
               f"ON CONFLICT(path) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in cols))
        return self.x(sql, [rec[c] for c in cols]).lastrowid

    def seen(self, source_path: str, size: int, mtime: float) -> str | None:
        r = self.q("SELECT sha256 FROM seen_sources WHERE source_path=? AND size=? AND mtime=?",
                   (source_path, size, mtime))
        return r[0]["sha256"] if r else None

    def mark_seen(self, source_path: str, size: int, mtime: float, sha: str) -> None:
        self.x("INSERT OR REPLACE INTO seen_sources VALUES (?,?,?,?)", (source_path, size, mtime, sha))

    def start_run(self, source: str) -> int:
        return self.x("INSERT INTO import_runs (source) VALUES (?)", (source,)).lastrowid

    def finish_run(self, run_id: int, **counts) -> None:
        sets = ",".join(f"{k}=?" for k in counts)
        self.x(f"UPDATE import_runs SET {sets}, finished_at=datetime('now') WHERE id=?",
               [*counts.values(), run_id])
