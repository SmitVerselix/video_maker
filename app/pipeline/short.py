"""Phase 2 pipeline: script → Hindi voiceover → highlighted captions → 9:16 MP4."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.brand import theme
from app.config import OUTPUT_DIR, get_settings
from app.media import media_duration
from app.pipeline.align import CaptionWord, align, clean_script
from app.pipeline.captions import CaptionRenderer, group_words
from app.pipeline.tts import synthesize
from app.render.background import Background
from app.render.writer import render_video

StageFn = Callable[[str, float], None]  # (stage name, overall progress 0..1)

SHORTS_MAX_SECONDS = 180


@dataclass
class ShortResult:
    folder: Path
    video: Path
    duration: float
    words: list[CaptionWord]
    render_seconds: float
    warnings: list[str]


def make_short(
    script: str,
    voice: str | None = None,
    out_dir: Path | None = None,
    on_stage: StageFn | None = None,
) -> ShortResult:
    script = clean_script(script)
    if not script:
        raise ValueError("The script is empty.")
    voice = voice or get_settings().default_voice
    folder = out_dir or OUTPUT_DIR / "videos" / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    stage = on_stage or (lambda name, p: None)
    started = time.monotonic()
    warnings: list[str] = []

    (folder / "script.txt").write_text(script + "\n", encoding="utf-8")

    stage("voice", 0.0)
    voice_path = folder / "voice.mp3"
    tts_words = synthesize(script, voice_path, voice)
    audio_seconds = media_duration(voice_path)
    (folder / "tts_words.json").write_text(json.dumps([w.to_dict() for w in tts_words], ensure_ascii=False, indent=1), encoding="utf-8")

    stage("captions", 0.08)
    words = align(script, tts_words, audio_seconds)
    (folder / "captions.json").write_text(json.dumps([w.to_dict() for w in words], ensure_ascii=False, indent=1), encoding="utf-8")

    vcfg = theme()["video"]
    size = tuple(vcfg["short_size"])
    duration = audio_seconds + vcfg["tail_seconds"]
    if duration > SHORTS_MAX_SECONDS:
        warnings.append(f"Video is {duration:.0f}s; YouTube Shorts must be {SHORTS_MAX_SECONDS}s or less.")

    bg = Background(size)
    captions = CaptionRenderer(group_words(words), size)

    def draw(t: float):
        frame = bg.frame(t)
        captions.draw(frame, t)
        return frame

    stage("render", 0.1)
    video = render_video(
        folder / "video.mp4", size, vcfg["fps"], duration, draw, audio_path=voice_path,
        progress=lambda p: stage("render", 0.1 + 0.9 * p),
    )
    stage("done", 1.0)

    result = ShortResult(folder, video, duration, words, time.monotonic() - started, warnings)
    (folder / "meta.json").write_text(json.dumps({
        "voice": voice, "duration": round(duration, 2), "words": len(words),
        "render_seconds": round(result.render_seconds, 1), "warnings": warnings,
        "created": datetime.now().isoformat(timespec="seconds"),
    }, indent=1), encoding="utf-8")
    return result
