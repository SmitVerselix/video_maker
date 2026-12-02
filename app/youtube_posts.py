"""Posting videos to YouTube: requests, a background upload worker, status and stats.

One row per upload attempt in the library database. The upload runs in its own worker
thread (separate from video rendering), step by step: upload → processing → thumbnail
→ subtitles → done. Retry continues from the step that failed: an already-uploaded
video is never uploaded twice.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from app import library
from app.pipeline.posting import clean_tags
from app.services import youtube
from app.services import youtube_upload as yt

log = logging.getLogger(__name__)

STATS_MAX_AGE = 30 * 60  # seconds between stats refreshes
CATEGORIES = {
    "24": "Entertainment", "22": "People & Blogs", "27": "Education", "28": "Science & Technology",
    "20": "Gaming", "23": "Comedy", "1": "Film & Animation", "10": "Music", "17": "Sports", "25": "News & Politics",
    "26": "Howto & Style", "19": "Travel & Events",
}
VISIBILITIES = ("public", "unlisted", "private")
ACTIVE = ("queued", "uploading", "processing", "finishing")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS youtube_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT NOT NULL,
    created TEXT NOT NULL,
    status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0,
    request TEXT NOT NULL,
    youtube_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    warnings TEXT NOT NULL DEFAULT '[]',
    finished TEXT NOT NULL DEFAULT '',
    views INTEGER, likes INTEGER, comments INTEGER,
    privacy_now TEXT NOT NULL DEFAULT '',
    stats_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS youtube_posts_video ON youtube_posts (video_id);
"""


@contextmanager
def _db():
    with library._db() as conn:  # same file and lock as the video library
        conn.executescript(_SCHEMA)
        yield conn


class PostError(ValueError):
    """Invalid post request. The message is shown to the user."""


@dataclass
class PostRequest:
    title: str
    description: str = ""
    tags: list[str] = field(default_factory=list)
    category_id: str = "24"
    language: str = "hi"
    visibility: str = "public"
    publish_at: str | None = None  # UTC, "YYYY-MM-DDTHH:MM:SSZ"; None = post now
    made_for_kids: bool | None = None
    synthetic: bool | None = None
    thumbnail: bool = True
    captions: bool = True


def _safe_text(text: str) -> str:
    """YouTube rejects < and > in titles and descriptions: swap them for look-alikes."""
    return (text or "").replace("<", "‹").replace(">", "›")


def validate(req: PostRequest, now: datetime | None = None) -> PostRequest:
    now = now or datetime.now(timezone.utc)
    title = " ".join(_safe_text(req.title).split())
    if not title:
        raise PostError("Add a title.")
    if len(title) > 100:
        raise PostError(f"The title is {len(title)} characters; YouTube allows 100.")
    description = _safe_text(req.description).strip()
    if len(description.encode("utf-8")) > 5000:
        raise PostError("The description is longer than YouTube's 5,000-byte limit.")
    if req.visibility not in VISIBILITIES:
        raise PostError("Choose Public, Unlisted or Private.")
    if req.category_id not in CATEGORIES:
        raise PostError("Choose a category.")
    if req.made_for_kids is None:
        raise PostError("Choose whether the video is made for kids.")
    if req.synthetic is None:
        raise PostError("Choose whether the video contains realistic altered or AI-generated content.")
    publish_at = None
    if req.publish_at:
        try:
            when = datetime.fromisoformat(req.publish_at.replace("Z", "+00:00"))
        except ValueError as e:
            raise PostError("The schedule time isn't a valid date and time.") from e
        if when.tzinfo is None:
            raise PostError("The schedule time is missing its timezone.")
        when = when.astimezone(timezone.utc)
        if when < now + timedelta(minutes=2):
            raise PostError("Pick a schedule time at least a few minutes in the future.")
        if when > now + timedelta(days=365):
            raise PostError("Pick a schedule time within the next year.")
        publish_at = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    return PostRequest(title=title, description=description, tags=clean_tags(req.tags),
                       category_id=req.category_id, language=req.language or "hi",
                       visibility="private" if publish_at else req.visibility, publish_at=publish_at,
                       made_for_kids=bool(req.made_for_kids), synthetic=bool(req.synthetic),
                       thumbnail=req.thumbnail, captions=req.captions)


# ---------- rows ----------

def _row(r) -> dict:
    d = dict(r)
    d["request"] = json.loads(d["request"])
    d["warnings"] = json.loads(d["warnings"] or "[]")
    d["url"] = f"https://youtu.be/{d['youtube_id']}" if d["youtube_id"] else ""
    d["studio_url"] = f"https://studio.youtube.com/video/{d['youtube_id']}/edit" if d["youtube_id"] else ""
    return d


def get(post_id: int) -> dict | None:
    with _db() as db:
        r = db.execute("SELECT * FROM youtube_posts WHERE id = ?", (post_id,)).fetchone()
    return _row(r) if r else None


def latest_for(video_id: str) -> dict | None:
    with _db() as db:
        r = db.execute("SELECT * FROM youtube_posts WHERE video_id = ? ORDER BY id DESC LIMIT 1", (video_id,)).fetchone()
    return _row(r) if r else None


def latest_for_all() -> dict[str, dict]:
    with _db() as db:
        rows = db.execute("SELECT * FROM youtube_posts WHERE id IN (SELECT MAX(id) FROM youtube_posts GROUP BY video_id)").fetchall()
    return {r["video_id"]: _row(r) for r in rows}


_FIELDS = {"status", "progress", "youtube_id", "error", "warnings", "finished", "views", "likes", "comments",
           "privacy_now", "stats_at"}


def _update(post_id: int, **fields) -> None:
    if set(fields) - _FIELDS:
        raise ValueError(f"unknown fields {set(fields) - _FIELDS}")
    if "warnings" in fields:
        fields["warnings"] = json.dumps(fields["warnings"], ensure_ascii=False)
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _db() as db:
        db.execute(f"UPDATE youtube_posts SET {cols} WHERE id = ?", [*fields.values(), post_id])  # noqa: S608


def already_posted(video_id: str) -> dict | None:
    p = latest_for(video_id)
    return p if p and p["youtube_id"] and p["status"] in ("published", "scheduled") else None


def create(video_id: str, req: PostRequest) -> dict:
    with _db() as db:
        cur = db.execute("INSERT INTO youtube_posts (video_id, created, status, request) VALUES (?, ?, 'queued', ?)",
                         (video_id, datetime.now().isoformat(timespec="seconds"), json.dumps(asdict(req), ensure_ascii=False)))
        post_id = cur.lastrowid
    submit(post_id)
    return get(post_id)


def startup_sync() -> None:
    """Uploads interrupted by an app restart: mark them so the user can Retry."""
    with _db() as db:
        db.execute("UPDATE youtube_posts SET status = 'failed', error = CASE WHEN youtube_id = '' "
                   "THEN 'Interrupted: the app was closed during the upload. Click Retry.' "
                   "ELSE 'Interrupted after the upload: the video is on YouTube; click Retry to finish the thumbnail/subtitles.' END "
                   "WHERE status IN ('queued', 'uploading', 'processing', 'finishing')")


# ---------- worker ----------

_queue: queue.Queue[int] = queue.Queue()
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()


def submit(post_id: int) -> None:
    global _worker
    _queue.put(post_id)
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run_forever, name="youtube-uploader", daemon=True)
            _worker.start()


def retry(post_id: int) -> dict:
    p = get(post_id)
    if p is None:
        raise KeyError(post_id)
    if p["status"] in ACTIVE:
        raise PostError("This upload is still running.")
    _update(post_id, status="queued", error="", progress=0 if not p["youtube_id"] else p["progress"])
    submit(post_id)
    return get(post_id)


def _run_forever() -> None:
    while True:
        post_id = _queue.get()
        try:
            run_post(post_id)
        except Exception:  # noqa: BLE001 - keep the worker alive
            log.exception("YouTube upload %s crashed", post_id)
        finally:
            _queue.task_done()


def run_post(post_id: int, http=None, sleep=time.sleep) -> None:
    p = get(post_id)
    if p is None:
        return
    req = PostRequest(**p["request"])
    video = library.get(p["video_id"])
    if video is None:
        _update(post_id, status="failed", error="The video was deleted from the Library.")
        return
    folder = video.folder
    http = http or yt.upload_client()
    warnings: list[str] = [w for w in p["warnings"] if not w.startswith(("Thumbnail", "Subtitles"))]
    youtube_id = p["youtube_id"]
    try:
        if not youtube_id:  # 1. upload (skipped on Retry if it already finished)
            _update(post_id, status="uploading", progress=0.0, error="")
            mp4 = folder / "video.mp4"
            if not mp4.exists():
                raise youtube.YouTubeError("video.mp4 is missing from this video's folder.")
            meta = yt.video_metadata(req.title, req.description, req.tags, req.category_id, req.language,
                                     req.visibility, req.publish_at, bool(req.made_for_kids), bool(req.synthetic))
            session = yt.start_session(meta, mp4.stat().st_size, http)
            last = {"t": 0.0}

            def progress(f: float) -> None:
                if time.monotonic() - last["t"] > 1 or f >= 1:
                    _update(post_id, progress=round(0.9 * f, 4))
                    last["t"] = time.monotonic()

            resource = yt.upload_video(session, mp4, http, progress, sleep=sleep)
            youtube_id = resource["id"]
            _update(post_id, youtube_id=youtube_id, progress=0.9)
            library.set_posted(p["video_id"], True)

        thumb = folder / "thumbnail.jpg"
        srt = folder / "captions.srt"
        want_thumb = req.thumbnail and thumb.exists()
        want_srt = req.captions and srt.exists()
        if want_thumb:  # 2. wait for processing, then 3. thumbnail
            _update(post_id, status="processing")
            try:
                yt.wait_until_processed(youtube_id, http, sleep=sleep)
                _update(post_id, status="finishing")
                yt.set_thumbnail(youtube_id, thumb, http)
            except youtube.YouTubeError as e:
                warnings.append(f"Thumbnail not set: {e}")
        if want_srt:  # 4. subtitles
            _update(post_id, status="finishing")
            try:
                yt.upload_captions(youtube_id, srt, http, language=req.language or "hi")
            except youtube.YouTubeError as e:
                warnings.append(f"Subtitles not uploaded: {e}")
    except youtube.YouTubeError as e:
        _update(post_id, status="failed", error=str(e), warnings=warnings)
        return
    except Exception as e:  # noqa: BLE001 - unexpected: report, keep the worker alive
        log.exception("YouTube upload %s failed", post_id)
        _update(post_id, status="failed", error=f"Unexpected error: {type(e).__name__}: {str(e)[:200]}", warnings=warnings)
        return
    _update(post_id, status="scheduled" if req.publish_at else "published", progress=1.0, error="",
            warnings=warnings, finished=datetime.now().isoformat(timespec="seconds"))


# ---------- stats ----------

def refresh_stats(force: bool = False, http=None) -> int:
    """Update views/likes/comments and detect scheduled videos that went live. Returns how many were refreshed."""
    cutoff = 0 if force else time.time() - STATS_MAX_AGE
    with _db() as db:
        rows = db.execute("SELECT id, youtube_id, status FROM youtube_posts WHERE youtube_id != '' AND "
                          "status IN ('published', 'scheduled') AND stats_at < ?", (cutoff,)).fetchall()
    if not rows:
        return 0
    status = youtube.status("127.0.0.1")
    if not status["connected"]:
        return 0
    stats = yt.video_stats([r["youtube_id"] for r in rows], http or yt.upload_client())
    now = time.time()
    for r in rows:
        s = stats.get(r["youtube_id"])
        if s is None:  # deleted on YouTube
            _update(r["id"], status="removed", stats_at=now, privacy_now="")
            continue
        fields = {"views": s["views"], "likes": s["likes"], "comments": s["comments"], "privacy_now": s["privacy"],
                  "stats_at": now}
        if r["status"] == "scheduled" and s["privacy"] == "public":
            fields["status"] = "published"
        _update(r["id"], **fields)
    return len(rows)


def summary(p: dict | None) -> dict | None:
    """The parts of a post the pages need."""
    if not p:
        return None
    req = p["request"]
    return {k: p[k] for k in ("id", "status", "progress", "youtube_id", "url", "studio_url", "error", "warnings",
                              "views", "likes", "comments", "privacy_now", "finished")} | {
        "title": req.get("title"), "visibility": req.get("visibility"), "publish_at": req.get("publish_at")}

