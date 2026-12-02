"""Parallel rendering: split the video into segments, draw them in separate processes, join losslessly.

Drawing frames is pure Python, so one process uses one CPU core. Several processes,
each with its own FFmpeg encoder, use the whole machine. Segments are encoded with
identical settings, joined without re-encoding, and the audio is added at the end.
If anything goes wrong with the parallel path, it falls back to a single process.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import os
import queue as queue_mod
import shutil
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from app.config import get_settings
from app.render.plan import Drawer, RenderPlan
from app.render.writer import ProgressFn, concat_and_mux, render_video

log = logging.getLogger(__name__)

MIN_SEGMENT_SECONDS = 6.0  # shorter segments aren't worth a process start-up


def auto_workers() -> int:
    """Default: about one worker per physical core (each worker's encoder adds threads), at most 6."""
    configured = get_settings().render_workers
    if configured > 0:
        return configured
    return max(1, min(6, (os.cpu_count() or 2) // 2))


def _segments(total_frames: int, fps: int, workers: int) -> list[tuple[int, int]]:
    n = max(1, min(workers, int(total_frames / (MIN_SEGMENT_SECONDS * fps))))
    edges = [round(i * total_frames / n) for i in range(n + 1)]
    return [(edges[i], edges[i + 1]) for i in range(n) if edges[i + 1] > edges[i]]


def _render_segment(plan: RenderPlan, out: str, start: int, end: int, progress_q, index: int, threads: int) -> str:
    """Runs in a worker process."""
    drawer = Drawer(plan)
    try:
        render_video(out, plan.size, plan.fps, plan.total, drawer, start_frame=start, end_frame=end,
                     threads=threads, progress=lambda p: progress_q.put((index, p)))
    finally:
        drawer.close()
    return out


def render_plan(plan: RenderPlan, out_path: Path, audio_path: Path, progress: ProgressFn | None = None,
                workers: int | None = None) -> Path:
    """Render ``plan`` to ``out_path`` with ``audio_path`` muxed in, using several processes when worthwhile."""
    workers = auto_workers() if workers is None else workers
    segments = _segments(plan.total_frames, plan.fps, workers)
    if len(segments) > 1:
        try:
            return _render_parallel(plan, out_path, audio_path, segments, progress)
        except Exception:  # noqa: BLE001 - never lose a video to the speed-up
            log.exception("Parallel rendering failed; rendering in a single process instead")
    drawer = Drawer(plan)
    try:
        return render_video(out_path, plan.size, plan.fps, plan.total, drawer, audio_path=audio_path,
                            progress=progress)
    finally:
        drawer.close()


def _render_parallel(plan: RenderPlan, out_path: Path, audio_path: Path, segments: list[tuple[int, int]],
                     progress: ProgressFn | None) -> Path:
    tmp = out_path.parent / ".segments"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    paths = [tmp / f"part{i:02d}.mp4" for i in range(len(segments))]
    weights = [(e - s) / plan.total_frames for s, e in segments]
    done = [0.0] * len(segments)
    threads = max(1, (os.cpu_count() or 2) // len(segments))
    ctx = mp.get_context("spawn")  # same behaviour on macOS, Windows and Linux
    try:
        with ctx.Manager() as manager, ProcessPoolExecutor(max_workers=len(segments), mp_context=ctx) as pool:
            q = manager.Queue()
            futures = [pool.submit(_render_segment, plan, str(p), s, e, q, i, threads)
                       for i, (p, (s, e)) in enumerate(zip(paths, segments))]
            while not all(f.done() for f in futures):
                try:
                    i, p = q.get(timeout=0.5)
                    done[i] = p
                    if progress:
                        progress(0.97 * sum(d * w for d, w in zip(done, weights)))
                except queue_mod.Empty:
                    pass
                for f in futures:
                    if f.done() and f.exception():
                        raise f.exception()
            for f in futures:
                f.result()
        started = time.monotonic()
        concat_and_mux(paths, audio_path, out_path, plan.total)
        log.info("Joined %d segments in %.1fs", len(paths), time.monotonic() - started)
        if progress:
            progress(1.0)
        return out_path
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
