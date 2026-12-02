"""Script → Hindi voiceover → scenes with visuals → highlighted captions → 9:16 MP4."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from app.brand import theme
from app.config import OUTPUT_DIR, get_settings
from app.media import media_duration
from app.pipeline.align import CaptionWord, align, clean_script
from app.pipeline.captions import CaptionRenderer, group_words
from app.pipeline.planner import ScenePlan, allowed_visuals, plan_scenes
from app.pipeline.scenes import split_scenes
from app.pipeline.transliterate import to_roman
from app.pipeline.tts import synthesize
from app.pipeline.visuals import SceneAsset, VisualResolver
from app.render.scene_track import SceneTrack
from app.render.writer import render_video
from app.services.gemini import Gemini

StageFn = Callable[[str, float], None]  # (stage name, overall progress 0..1)

SHORTS_MAX_SECONDS = 180
CAPTION_SCRIPTS = ("devanagari", "roman")

# Share of the overall progress bar each stage ends at.
_P = {"voice": 0.0, "captions": 0.06, "planning": 0.08, "visuals": 0.12, "render": 0.30, "done": 1.0}


@dataclass
class ShortResult:
    folder: Path
    video: Path
    duration: float
    words: list[CaptionWord]
    assets: list[SceneAsset]
    render_seconds: float
    warnings: list[str]


def _roman_headlines(headlines: list[str], gemini: Gemini | None) -> list[str]:
    """Transliterate each text word by word (one Gemini call for all of them)."""
    flat = [w for h in headlines for w in h.split()]
    roman = iter(to_roman(flat, gemini))
    return [" ".join(next(roman) for _ in h.split()) for h in headlines]


_GRAPHIC_TEXT = ("headline", "number", "label", "left", "right")


def _romanize_graphics(plans: list[ScenePlan], gemini: Gemini | None) -> None:
    """On-screen graphic text follows the caption script (Roman Hinglish), all in one Gemini call."""
    texts: list[str] = []
    for p in plans:
        texts += [getattr(p.graphic, f) for f in _GRAPHIC_TEXT] + list(p.graphic.items)
    roman = iter(_roman_headlines(texts, gemini))
    for p in plans:
        for f in _GRAPHIC_TEXT:
            setattr(p.graphic, f, next(roman))
        p.graphic.items = [next(roman) for _ in p.graphic.items]


def make_short(
    script: str,
    voice: str | None = None,
    out_dir: Path | None = None,
    on_stage: StageFn | None = None,
    caption_script: str = "devanagari",
    uploads: list[Path] | None = None,
    gemini: Gemini | None = None,
    resolver: VisualResolver | None = None,
) -> ShortResult:
    script = clean_script(script)
    if not script:
        raise ValueError("The script is empty.")
    if caption_script not in CAPTION_SCRIPTS:
        raise ValueError(f"caption_script must be one of {CAPTION_SCRIPTS}")
    voice = voice or get_settings().default_voice
    gemini = gemini if gemini is not None else Gemini.from_settings()
    folder = out_dir or OUTPUT_DIR / "videos" / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    user_stage = on_stage or (lambda name, p: None)
    started = time.monotonic()
    timings: dict[str, float] = {}
    current = {"name": None, "since": started}

    def stage(name: str, p: float) -> None:
        if name != current["name"]:  # record how long each stage took (see meta.json)
            now = time.monotonic()
            if current["name"]:
                timings[current["name"]] = round(now - current["since"], 1)
            current["name"], current["since"] = name, now
        user_stage(name, p)

    warnings: list[str] = []
    seed = int(hashlib.sha1(script.encode()).hexdigest()[:6], 16)
    vcfg = theme()["video"]
    size = tuple(vcfg["short_size"])
    fps = vcfg["fps"]

    def dump(name: str, data) -> None:
        (folder / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    (folder / "script.txt").write_text(script + "\n", encoding="utf-8")

    # 1. Voice
    stage("voice", _P["voice"])
    voice_path = folder / "voice.mp3"
    tts_words = synthesize(script, voice_path, voice)
    audio_seconds = media_duration(voice_path)
    dump("tts_words.json", [w.to_dict() for w in tts_words])
    duration = audio_seconds + vcfg["tail_seconds"]
    if duration > SHORTS_MAX_SECONDS:
        warnings.append(f"Video is {duration:.0f}s; YouTube Shorts must be {SHORTS_MAX_SECONDS}s or less.")

    # 2. Captions
    stage("captions", _P["captions"])
    words = align(script, tts_words, audio_seconds)  # as written: used for planning
    caption_words = [replace(w) for w in words]  # what appears on screen
    if caption_script == "roman":
        for w, roman in zip(caption_words, to_roman([w.text for w in words], gemini)):
            w.text = roman
    dump("captions.json", [w.to_dict() for w in caption_words])

    # 3. Scenes + plan (always from the original script, so stock searches and prompts make sense)
    stage("planning", _P["planning"])
    scenes = split_scenes(words, duration)
    if not gemini:
        warnings.append("No Gemini key: visuals were planned offline (add GEMINI_API_KEY for smarter visuals).")
    resolver = resolver or VisualResolver(size, seed=seed)
    visuals = allowed_visuals(bool(uploads), bool(resolver.stock), resolver.ai_budget)
    plans = plan_scenes(scenes, script, uploads or [], gemini, visuals)
    if caption_script == "roman":
        _romanize_graphics(plans, gemini)

    # 4. Visuals
    stage("visuals", _P["visuals"])
    span = _P["render"] - _P["visuals"]
    assets = resolver.resolve_all(plans, scenes, on_progress=lambda p: stage("visuals", _P["visuals"] + span * p))
    fallbacks = [a for a in assets if "fallback after" in a.note]
    if fallbacks:
        warnings.append(f"{len(fallbacks)} of {len(assets)} scenes used a fallback visual (see scenes.json).")
    dump("scenes.json", [
        {"scene": s.to_dict(), "plan": p.to_dict(), "asset": a.to_dict()}
        for s, p, a in zip(scenes, plans, assets)
    ])

    # 5. Render
    track = SceneTrack(scenes, assets, size, fps)
    captions = CaptionRenderer(group_words(caption_words), size)

    def draw(t: float):
        frame = track.frame(t)
        captions.draw(frame, t)
        return frame

    stage("render", _P["render"])
    try:
        video = render_video(folder / "video.mp4", size, fps, duration, draw, audio_path=voice_path,
                             progress=lambda p: stage("render", _P["render"] + (1 - _P["render"]) * p))
    finally:
        track.close()
    stage("done", _P["done"])

    credits = sorted({a.credit for a in assets if a.credit})
    result = ShortResult(folder, video, duration, caption_words, assets, time.monotonic() - started, warnings)
    dump("meta.json", {
        "voice": voice, "caption_script": caption_script, "duration": round(duration, 2),
        "words": len(words), "scenes": len(scenes),
        "visual_sources": {src: sum(a.source == src for a in assets) for src in sorted({a.source for a in assets})},
        "gemini_model": gemini.model_in_use if gemini else None,
        "credits": credits, "render_seconds": round(result.render_seconds, 1), "stage_seconds": timings,
        "warnings": warnings,
        "created": datetime.now().isoformat(timespec="seconds"),
    })
    return result
