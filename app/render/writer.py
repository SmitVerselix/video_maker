"""Pipe Pillow frames straight into FFmpeg and mux the audio: YouTube-ready MP4."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from app.media import ffmpeg_exe

ProgressFn = Callable[[float], None]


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
) -> Path:
    """Render ``duration`` seconds by calling ``draw_frame(t)`` for every frame (RGB, ``size``)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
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
    if audio_path:
        # YouTube normalises loudness to about -14 LUFS; match it so the voice isn't turned down/up.
        cmd += ["-map", "1:a", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += ["-t", f"{duration:.3f}", "-movflags", "+faststart", str(out_path)]

    total = max(1, round(duration * fps))
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err)
        assert proc.stdin is not None
        try:
            for i in range(total):
                frame = draw_frame(i / fps)
                if frame.size != size or frame.mode != "RGB":
                    raise ValueError(f"frame {i} is {frame.mode} {frame.size}, expected RGB {size}")
                proc.stdin.write(frame.tobytes())
                if progress and (i % fps == 0 or i == total - 1):
                    progress((i + 1) / total)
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
