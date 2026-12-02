"""Pipe Pillow frames straight into FFmpeg and mux the audio: YouTube-ready MP4."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from app.media import ffmpeg_exe

ProgressFn = Callable[[float], None]

# YouTube normalises loudness to about -14 LUFS; match it so the voice isn't turned down/up.
AUDIO_ARGS = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]


def render_video(
    out_path: str | Path,
    size: tuple[int, int],
    fps: int,
    duration: float,
    draw_frame: Callable[[float], Image.Image],
    audio_path: str | Path | None = None,
    progress: ProgressFn | None = None,
    crf: int = 20,
    preset: str = "veryfast",
    start_frame: int = 0,
    end_frame: int | None = None,
    threads: int | None = None,
) -> Path:
    """Render frames ``start_frame``..``end_frame`` (default: all of ``duration``) by calling
    ``draw_frame(t)`` for each (RGB, ``size``). With ``audio_path`` the audio is muxed in.
    A frame range renders one segment of a longer video (see app.render.parallel)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    end_frame = max(1, round(duration * fps)) if end_frame is None else end_frame
    count = max(1, end_frame - start_frame)
    cmd = [
        ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
    ]
    if audio_path:
        cmd += ["-i", str(audio_path)]
    cmd += [
        "-map", "0:v",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-r", str(fps),
    ]
    if threads:
        cmd += ["-threads", str(threads)]
    if audio_path:
        cmd += ["-map", "1:a", *AUDIO_ARGS, "-t", f"{duration:.3f}"]
    cmd += ["-movflags", "+faststart", str(out_path)]

    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err)
        assert proc.stdin is not None
        try:
            for n, i in enumerate(range(start_frame, start_frame + count)):
                frame = draw_frame(i / fps)
                if frame.size != size or frame.mode != "RGB":
                    raise ValueError(f"frame {i} is {frame.mode} {frame.size}, expected RGB {size}")
                proc.stdin.write(frame.tobytes())
                if progress and (n % fps == 0 or n == count - 1):
                    progress((n + 1) / count)
            proc.stdin.close()
        except BrokenPipeError:
            pass  # FFmpeg died; the error is reported below
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        code = proc.wait()
        if code != 0:
            err.seek(0)
            raise RuntimeError(f"FFmpeg failed ({code}): {err.read().decode(errors='replace')[-2000:]}")
    return out_path


def concat_and_mux(segments: list[Path], audio_path: Path, out_path: Path, duration: float) -> Path:
    """Join video segments without re-encoding them, then add the (loudness-normalised) audio."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    listing = out_path.parent / f".{out_path.stem}-segments.txt"
    listing.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in segments), encoding="utf-8")
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", str(listing), "-i", str(audio_path),
           "-map", "0:v", "-map", "1:a", "-c:v", "copy", *AUDIO_ARGS,
           "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out_path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    finally:
        listing.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg could not join the video segments: {proc.stderr[-2000:]}")
    return out_path
