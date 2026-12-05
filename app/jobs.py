"""Background video jobs: one at a time, in a worker thread, with progress saved to the library."""

from __future__ import annotations

import json
import logging
import queue
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app import library

log = logging.getLogger(__name__)


@dataclass
class JobRequest:
    script: str
    voice: str | None = None
    caption_script: str = "devanagari"
    post_language: str | None = None
    options: dict = field(default_factory=dict)  # VideoOptions overrides (intro, outro, music, ...)
    uploads: list[str] = field(default_factory=list)  # file names inside <folder>/uploads/
    video_format: str = "short"
    voice_speed: int | None = None
    visual_style: str = "cinematic"  # "stickman" for videos made on the Stickman tab

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "request.json").write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, folder: Path) -> JobRequest:
        return cls(**json.loads((folder / "request.json").read_text(encoding="utf-8")))


_queue: queue.Queue[str] = queue.Queue()
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()


def _ensure_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run_forever, name="video-worker", daemon=True)
            _worker.start()


def submit(video_id: str) -> None:
    """Queue a video whose folder already holds request.json (and uploads/)."""
    _queue.put(video_id)
    _ensure_worker()


def queue_position(video_id: str) -> int:
    """0 if not waiting, else 1-based place in line."""
    waiting = list(_queue.queue)
    return waiting.index(video_id) + 1 if video_id in waiting else 0


def retry(video_id: str) -> str:
    """Make a new video from a previous video's request (and uploads). Returns the new id."""
    old = library.get(video_id)
    if old is None:
        raise KeyError(video_id)
    req = JobRequest.load(old.folder)
    new_id = library.new_id()
    new_folder = library.videos_dir() / new_id
    if (old.folder / "uploads").exists():
        shutil.copytree(old.folder / "uploads", new_folder / "uploads")
    req.save(new_folder)
    library.create(new_id, video_format=req.video_format, style=req.visual_style)
    submit(new_id)
    return new_id


def _friendly(e: Exception) -> str:
    """Turn an exception into a message a non-programmer can act on."""
    import errno

    text = str(e) or type(e).__name__
    name = type(e).__name__
    if name == "DiskSpaceError" or getattr(e, "errno", None) == errno.ENOSPC or "No space left" in text:
        return text if name == "DiskSpaceError" else "Your disk is full. Delete old videos in the Library or free up space, then click Try again."
    if name == "VoiceError" or "Edge TTS" in text or "edge" in type(e).__module__.lower():
        return f"The voice service didn't respond (check your internet connection). Details: {text[:300]}"
    if "FFmpeg" in text:
        return f"Encoding the video failed. Click Try again; if it keeps failing, run the health check on the Status page. Details: {text[:300]}"
    if isinstance(e, MemoryError):
        return "The computer ran out of memory. Close other apps (or set Render speed to 1 in Settings) and try again."
    return text[:500]


def run_job(video_id: str) -> None:
    from app.pipeline.short import VideoOptions, make_short  # heavy imports only when a job runs

    v = library.get(video_id)
    if v is None:
        return
    folder = v.folder
    try:
        req = JobRequest.load(folder)
    except (OSError, json.JSONDecodeError, TypeError) as e:
        library.update(video_id, status="failed", error=f"Couldn't read the request: {e}")
        return

    library.update(video_id, status="running", stage="starting", progress=0.0, error="")
    last = {"t": 0.0, "stage": ""}

    def on_stage(stage: str, p: float) -> None:
        now = time.monotonic()
        if stage != last["stage"] or now - last["t"] > 0.5:  # throttle database writes
            library.update(video_id, stage=stage, progress=round(p, 4))
            last.update(t=now, stage=stage)

    try:
        uploads = [folder / "uploads" / name for name in req.uploads]
        result = make_short(
            req.script, voice=req.voice, out_dir=folder, on_stage=on_stage, caption_script=req.caption_script,
            uploads=[u for u in uploads if u.exists()], options=VideoOptions.from_theme(**req.options),
            post_language=req.post_language, video_format=req.video_format, voice_speed=req.voice_speed,
            visual_style=req.visual_style)
    except Exception as e:  # noqa: BLE001 - report every failure to the user
        log.exception("Video %s failed", video_id)
        library.update(video_id, status="failed", error=_friendly(e))
        return
    title = (result.posting.titles[0] if result.posting and result.posting.titles
             else " ".join(req.script.split()[:8]))
    library.update(video_id, status="done", stage="done", progress=1.0, title=title,
                   duration=round(result.duration, 1), format=req.video_format)


def _run_forever() -> None:
    while True:
        video_id = _queue.get()
        try:
            run_job(video_id)
        except Exception:  # noqa: BLE001 - keep the worker alive no matter what
            log.exception("Worker crashed on %s", video_id)
        finally:
            _queue.task_done()
