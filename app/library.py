"""The video library: one SQLite row per video (status, progress, title, posted).

Files live in output/videos/<id>/. The database only indexes them, so videos
made from the command line are imported automatically on start-up.
"""

from __future__ import annotations

import json
import secrets
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from app import config

STATUSES = ("queued", "running", "done", "failed")
_lock = threading.RLock()


def videos_dir() -> Path:
    return config.OUTPUT_DIR / "videos"


def db_path() -> Path:
    return config.DATA_DIR / "library.db"


@dataclass
class Video:
    id: str
    created: str
    status: str
    stage: str = ""
    progress: float = 0.0
    error: str = ""
    title: str = ""
    duration: float = 0.0
    posted: bool = False
    posted_at: str = ""
    format: str = "short"
    style: str = "cinematic"  # visual style: "cinematic" or "stickman"

    @property
    def folder(self) -> Path:
        return videos_dir() / self.id

    def to_dict(self) -> dict:
        d = asdict(self)
        d["has_video"] = (self.folder / "video.mp4").exists()
        d["has_thumbnail"] = (self.folder / "thumbnail.jpg").exists()
        d["has_srt"] = (self.folder / "captions.srt").exists()
        return d


_SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    created TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    progress REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    duration REAL NOT NULL DEFAULT 0,
    posted INTEGER NOT NULL DEFAULT 0,
    posted_at TEXT NOT NULL DEFAULT '',
    format TEXT NOT NULL DEFAULT 'short',
    style TEXT NOT NULL DEFAULT 'cinematic'
);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after a library database was created."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(videos)")}
    if "format" not in cols:
        conn.execute("ALTER TABLE videos ADD COLUMN format TEXT NOT NULL DEFAULT 'short'")
    if "style" not in cols:
        conn.execute("ALTER TABLE videos ADD COLUMN style TEXT NOT NULL DEFAULT 'cinematic'")


@contextmanager
def _db():
    with _lock:
        path = db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(_SCHEMA)
            _migrate(conn)
            yield conn
            conn.commit()
        finally:
            conn.close()


def _row(r: sqlite3.Row) -> Video:
    d = dict(r)
    d["posted"] = bool(d["posted"])
    return Video(**d)


def new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def valid_id(video_id: str) -> bool:
    """IDs are folder names we created; reject anything that could escape the videos folder."""
    return bool(video_id) and all(c.isalnum() or c in "-_" for c in video_id) and len(video_id) <= 64


def create(video_id: str, status: str = "queued", video_format: str = "short", style: str = "cinematic") -> Video:
    v = Video(id=video_id, created=datetime.now().isoformat(timespec="seconds"), status=status, format=video_format,
              style=style)
    with _db() as db:
        db.execute("INSERT INTO videos (id, created, status, format, style) VALUES (?, ?, ?, ?, ?)",
                   (v.id, v.created, v.status, v.format, v.style))
    return v


def get(video_id: str) -> Video | None:
    if not valid_id(video_id):
        return None
    with _db() as db:
        r = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
    return _row(r) if r else None


def list_videos(posted: bool | None = None, query: str = "") -> list[Video]:
    sql, args = "SELECT * FROM videos WHERE 1=1", []
    if posted is not None:
        sql += " AND posted = ?"
        args.append(int(posted))
    if query:
        sql += " AND title LIKE ?"
        args.append(f"%{query}%")
    with _db() as db:
        rows = db.execute(sql + " ORDER BY created DESC, id DESC", args).fetchall()
    return [_row(r) for r in rows]


_FIELDS = {"status", "stage", "progress", "error", "title", "duration", "posted", "posted_at", "format", "style"}


def update(video_id: str, **fields) -> None:
    bad = set(fields) - _FIELDS
    if bad:
        raise ValueError(f"unknown fields {bad}")
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _db() as db:
        db.execute(f"UPDATE videos SET {cols} WHERE id = ?", [*fields.values(), video_id])  # noqa: S608 - names whitelisted


def set_posted(video_id: str, posted: bool) -> None:
    update(video_id, posted=int(posted), posted_at=datetime.now().isoformat(timespec="seconds") if posted else "")


def delete(video_id: str) -> bool:
    v = get(video_id)
    if v is None:
        return False
    folder = v.folder.resolve()
    if folder.parent == videos_dir().resolve() and folder.exists():
        shutil.rmtree(folder)
    with _db() as db:
        db.execute("DELETE FROM videos WHERE id = ?", (video_id,))
    return True


def startup_sync() -> None:
    """Mark jobs interrupted by an app restart as failed, and import finished folders not yet indexed."""
    with _db() as db:
        db.execute("UPDATE videos SET status = 'failed', error = 'Interrupted: the app was closed while this "
                   "video was being made. Click Try again.' WHERE status IN ('queued', 'running')")
        known = {r["id"] for r in db.execute("SELECT id FROM videos")}
    root = videos_dir()
    if not root.exists():
        return
    for folder in sorted(root.iterdir()):
        if folder.name in known or not valid_id(folder.name) or not (folder / "video.mp4").exists():
            continue
        meta = _read_json(folder / "meta.json")
        posting = _read_json(folder / "posting.json")
        title = (posting.get("titles") or [""])[0] if posting else ""
        with _db() as db:
            db.execute("INSERT INTO videos (id, created, status, title, duration, progress, format, style) "
                       "VALUES (?, ?, 'done', ?, ?, 1, ?, ?)",
                       (folder.name, meta.get("created") or datetime.fromtimestamp(folder.stat().st_mtime)
                        .isoformat(timespec="seconds"), title or _script_title(folder), float(meta.get("duration") or 0),
                        meta.get("format", "short"), meta.get("visual_style", "cinematic")))


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _script_title(folder: Path) -> str:
    try:
        text = (folder / "script.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return folder.name
    return " ".join(text.split()[:8])
