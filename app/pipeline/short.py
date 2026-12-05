"""Script → Hindi voiceover → scenes with visuals → highlighted captions → 9:16 MP4."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from app.audio.mixer import MixLevels, SfxEvent, mix
from app.audio.synth import make_music
from app.brand import theme
from app.config import OUTPUT_DIR, get_settings
from app.media import media_duration
from app.pipeline.align import CaptionWord, align, clean_script
from app.pipeline.pauses import tighten_pauses
from app.pipeline.planner import VISUAL_STYLES, ScenePlan, allowed_visuals, plan_scenes
from app.pipeline.posting import LANGUAGES, PostingKit, make_posting_kit, to_markdown
from app.pipeline.dialogue import voice_screenplay
from app.pipeline.scenes import split_scenes
from app.pipeline.screenplay import parse_screenplay
from app.pipeline.subtitles import group_subtitles, write_srt
from app.pipeline.transliterate import to_roman
from app.pipeline.tts import synthesize
from app.pipeline.visuals import SceneAsset, VisualResolver
from app.render.parallel import render_plan
from app.render.plan import RenderPlan
from app.render.scene_track import SceneTrack
from app.render.thumbnail import make_thumbnail
from app.services.gemini import Gemini

log = logging.getLogger(__name__)

StageFn = Callable[[str, float], None]  # (stage name, overall progress 0..1)

SHORTS_MAX_SECONDS = 180
UNVERIFIED_MAX_SECONDS = 15 * 60  # YouTube: longer uploads need a verified account
FORMATS = ("short", "long")
THUMBNAIL_SIZE = {"short": (1080, 1920), "long": (1280, 720)}
CAPTION_SCRIPTS = ("devanagari", "roman")

# Share of the overall progress bar each stage ends at.
_P = {"voice": 0.0, "captions": 0.06, "planning": 0.08, "visuals": 0.12, "audio": 0.28, "render": 0.30, "done": 1.0}


@dataclass
class VideoOptions:
    """Per-video switches. Defaults come from assets/brand/theme.json."""

    intro: bool = True
    outro: bool = True
    music: bool = True
    sfx: bool = True
    watermark: bool = True
    progress_bar: bool = True

    @classmethod
    def from_theme(cls, **overrides) -> VideoOptions:
        b, a = theme().get("branding", {}), theme().get("audio", {})
        opts = cls(intro=b.get("intro", True), outro=b.get("outro", True), music=a.get("music", True),
                   sfx=a.get("sfx", True), watermark=b.get("watermark", True), progress_bar=b.get("progress_bar", True))
        for k, v in overrides.items():
            if v is not None:
                setattr(opts, k, v)
        return opts


@dataclass
class ShortResult:
    folder: Path
    video: Path
    duration: float
    words: list[CaptionWord]
    assets: list[SceneAsset]
    render_seconds: float
    warnings: list[str]
    posting: PostingKit | None = None
    video_format: str = "short"
    thumbnail: Path | None = None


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
        texts += [getattr(p.graphic, f) for f in _GRAPHIC_TEXT] + list(p.graphic.items) + [p.stick.get("label", "")]
    roman = iter(_roman_headlines(texts, gemini))
    for p in plans:
        for f in _GRAPHIC_TEXT:
            setattr(p.graphic, f, next(roman))
        p.graphic.items = [next(roman) for _ in p.graphic.items]
        label = next(roman)
        if p.stick:  # a stickman scene's label is on-screen text too
            p.stick["label"] = label


def make_short(
    script: str,
    voice: str | None = None,
    out_dir: Path | None = None,
    on_stage: StageFn | None = None,
    caption_script: str = "devanagari",
    uploads: list[Path] | None = None,
    gemini: Gemini | None = None,
    resolver: VisualResolver | None = None,
    options: VideoOptions | None = None,
    post_language: str | None = None,
    video_format: str = "short",
    voice_speed: int | None = None,
    visual_style: str = "cinematic",
) -> ShortResult:
    """Make a video. ``video_format``: "short" (1080×1920, word-highlight captions) or
    "long" (1920×1080, bottom subtitles + captions.srt, chapters in the description).
    ``visual_style``: "cinematic" (photos, motion graphics, VOIDRUSH look) or "stickman"
    (every scene a code-drawn stick-figure cartoon on white; the user's uploads are not used).
    A stickman script can also be a screenplay in any format (scenes, narrator, characters talking,
    on-screen text): each speaker then gets their own voice and the scenes follow the script."""
    raw_script = (script or "").strip()
    script = clean_script(script)
    if not script:
        raise ValueError("The script is empty.")
    if caption_script not in CAPTION_SCRIPTS:
        raise ValueError(f"caption_script must be one of {CAPTION_SCRIPTS}")
    if visual_style not in VISUAL_STYLES:
        raise ValueError(f"visual_style must be one of {VISUAL_STYLES}")
    stickman = visual_style == "stickman"
    if stickman:
        uploads = []
    voice = voice or get_settings().default_voice
    voice_speed = get_settings().voice_speed if voice_speed is None else int(voice_speed)
    if not -50 <= voice_speed <= 100:
        raise ValueError("voice_speed must be between -50 and 100 (percent)")
    options = options or VideoOptions.from_theme()
    post_language = post_language or get_settings().default_post_language
    if post_language not in LANGUAGES:
        raise ValueError(f"post_language must be one of {list(LANGUAGES)}")
    gemini = gemini if gemini is not None else Gemini.from_settings()
    folder = out_dir or OUTPUT_DIR / "videos" / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    check_disk_space(folder, video_format)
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
    if video_format not in FORMATS:
        raise ValueError(f"video_format must be one of {FORMATS}")
    long_form = video_format == "long"
    size = tuple(vcfg["long_size"] if long_form else vcfg["short_size"])
    fps = vcfg["fps"]

    def dump(name: str, data) -> None:
        (folder / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    # A stickman screenplay (scenes, narrator, characters talking): read it before anything else
    stage("voice", _P["voice"])
    screenplay = parse_screenplay(raw_script, gemini) if stickman else None
    (folder / "script.txt").write_text((raw_script if screenplay else script) + "\n", encoding="utf-8")

    # 1. Voice: faster than Edge's default pace, with the long sentence pauses shortened
    max_pause = float(theme().get("voice", {}).get("max_pause", 0.35))
    voiced = None
    if screenplay:  # every line in its speaker's voice; scenes follow the script
        voiced = voice_screenplay(screenplay, folder, voice, voice_speed, max_pause, tail=vcfg["tail_seconds"])
        voice_path, tts_words, audio_seconds = voiced.voice_path, voiced.tts_words, voiced.audio_seconds
        pauses_removed = voiced.pauses_removed
        dump("screenplay.json", {**screenplay.to_dict(), "main": screenplay.main,
                                 "voices": {k: v.to_dict() for k, v in voiced.voices.items()},
                                 "timeline": [st.to_dict() for st in voiced.stories]})
    else:
        raw_voice = folder / "voice.mp3"
        tts_words = synthesize(script, raw_voice, voice, rate=f"{voice_speed:+d}%")
        voice_path = folder / "voice.wav"
        tts_words, pauses_removed = tighten_pauses(raw_voice, tts_words, voice_path, max_pause=max_pause)
        audio_seconds = media_duration(voice_path)
    dump("tts_words.json", [w.to_dict() for w in tts_words])
    duration = audio_seconds + vcfg["tail_seconds"]  # the narrated part ("content")
    bcfg = theme().get("branding", {})
    intro_len = float(bcfg.get("intro_seconds", 1.0)) if options.intro else 0.0
    outro_len = float(bcfg.get("outro_seconds", 2.0)) if options.outro else 0.0
    total = intro_len + duration + outro_len
    if not long_form and total > SHORTS_MAX_SECONDS:
        warnings.append(f"Video is {total:.0f}s; YouTube Shorts must be {SHORTS_MAX_SECONDS}s or less. "
                        "Make it as a long video instead.")
    if long_form and total > UNVERIFIED_MAX_SECONDS:
        warnings.append(f"Video is {total / 60:.1f} minutes: uploading videos over 15 minutes needs a verified "
                        "YouTube account.")

    # 2. Captions
    stage("captions", _P["captions"])
    words = voiced.words if voiced else align(script, tts_words, audio_seconds)  # as written: used for planning
    caption_words = [replace(w) for w in words]  # what appears on screen
    roman_already = bool(screenplay and screenplay.language != "hindi")  # English / Hinglish lines
    if caption_script == "roman" and not roman_already:
        for w, roman in zip(caption_words, to_roman([w.text for w in words], gemini)):
            w.text = roman
    dump("captions.json", [w.to_dict() for w in caption_words])

    # 3. Scenes + plan (always from the original script, so stock searches and prompts make sense)
    stage("planning", _P["planning"])
    scenes = voiced.scenes if voiced else split_scenes(words, duration, pacing=video_format)
    if not gemini:
        warnings.append("No Gemini key: visuals were planned offline (add GEMINI_API_KEY for smarter visuals).")
    resolver = resolver or VisualResolver(size, seed=seed)
    visuals = allowed_visuals(bool(uploads), bool(resolver.stock), resolver.ai_budget, visual_style)
    plans = plan_scenes(scenes, script, uploads or [], gemini, visuals, style=visual_style,
                        screenplay=screenplay, stories=voiced.stories if voiced else None)
    if caption_script == "roman" and not roman_already:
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

    # 5. Audio: voice + original music + sound effects
    stage("audio", _P["audio"])
    track = SceneTrack(scenes, assets, size, fps)
    events = _sound_effects(scenes, assets, track, intro_len, duration, outro_len) if options.sfx else []
    music = make_music(total, seed) if options.music else None
    acfg = theme().get("audio", {})
    levels = MixLevels(acfg.get("music_db", -20), acfg.get("music_gap_boost_db", 7), acfg.get("sfx_db", -7))
    features = [r for r in ((0.0, intro_len), (intro_len + duration, total)) if r[1] > r[0]]
    levels.music_feature_db = acfg.get("music_feature_db", -5)
    audio_path = mix(folder / "mix.wav", total, voice_path, voice_offset=intro_len, music=music,
                     events=events, levels=levels, feature_ranges=features)

    # 6. Posting kit + thumbnail, in the background while the video renders
    kit_box: dict = {}

    def build_posting_kit() -> None:
        try:
            kit, jpg = write_posting_kit(folder, script, post_language, gemini, video_format, total,
                                         scenes, plans, assets, intro_len, visual_style)
            kit_box.update(kit=kit, thumbnail=jpg)
        except Exception as e:  # noqa: BLE001 - the video itself must still be delivered
            log.exception("Posting kit failed")
            kit_box["error"] = str(e)

    kit_thread = threading.Thread(target=build_posting_kit, name="posting-kit", daemon=True)
    kit_thread.start()

    # 7. Render: intro → scenes + captions → outro, with watermark and progress bar (in parallel)
    if long_form:  # classic bottom subtitles + an .srt file for YouTube
        write_srt(folder / "captions.srt", group_subtitles(caption_words, size[0]), offset=intro_len)
    track.close()  # its cards were only needed for sound-effect timing; workers build their own
    plan = RenderPlan(size=size, fps=fps, intro_len=intro_len, duration=duration, outro_len=outro_len,
                      long_form=long_form, scenes=scenes, assets=assets, caption_words=caption_words,
                      watermark=options.watermark, progress_bar=options.progress_bar)
    stage("render", _P["render"])
    video = render_plan(plan, folder / "video.mp4", audio_path,
                        progress=lambda p: stage("render", _P["render"] + (1 - _P["render"]) * p))
    audio_path.unlink(missing_ok=True)  # ~11 MB per minute; the audio now lives in video.mp4
    voice_path.unlink(missing_ok=True)  # the tightened voice is in the mix; voice.mp3 (raw TTS) stays
    kit_thread.join(timeout=180)
    if "error" in kit_box or "kit" not in kit_box:
        warnings.append(f"Posting kit could not be made: {kit_box.get('error', 'timed out')}")
    elif kit_box["kit"].source != "gemini":
        warnings.append("Posting kit was written offline (no Gemini): check the titles before posting.")
    stage("done", _P["done"])

    credits = sorted({a.credit for a in assets if a.credit})
    result = ShortResult(folder, video, total, caption_words, assets, time.monotonic() - started, warnings,
                         posting=kit_box.get("kit"), thumbnail=kit_box.get("thumbnail"), video_format=video_format)
    dump("meta.json", {
        "voice": voice, "voice_speed": voice_speed, "pauses_removed": round(pauses_removed, 2),
        "caption_script": caption_script, "duration": round(total, 2),
        "options": asdict(options), "sound_effects": len(events), "post_language": post_language,
        "format": video_format, "visual_style": visual_style, "screenplay": bool(screenplay),
        "words": len(words), "scenes": len(scenes),
        "visual_sources": {src: sum(a.source == src for a in assets) for src in sorted({a.source for a in assets})},
        "gemini_model": gemini.model_in_use if gemini else None,
        "credits": credits, "render_seconds": round(result.render_seconds, 1), "stage_seconds": timings,
        "warnings": warnings,
        "created": datetime.now().isoformat(timespec="seconds"),
    })
    return result


def write_posting_kit(folder: Path, script: str, post_language: str, gemini: Gemini | None, video_format: str,
                      total: float, scenes, plans: list[ScenePlan], assets: list[SceneAsset],
                      intro_len: float, visual_style: str = "cinematic") -> tuple[PostingKit, Path]:
    """Make the posting kit + thumbnail and save posting.json, posting.md and thumbnail.png/jpg."""
    stickman = visual_style == "stickman"
    kit = make_posting_kit(script, post_language, gemini,
                           used_ai_images=any(a.source == "pollinations" for a in assets),
                           video_format=video_format, duration=total,
                           chapter_segments=chapter_segments(scenes, plans, intro_len) if video_format == "long" else None,
                           cartoon=stickman)
    if stickman:
        background = _stickman_thumbnail(folder, assets, THUMBNAIL_SIZE[video_format])
        grade = False  # and not dimmed: see make_thumbnail(dim=...)
    else:
        photo = _thumbnail_photo(assets)
        background = Path(photo.path) if photo and Path(photo.path).exists() else None
        grade = bool(photo and photo.source != "upload")
    _png, jpg = make_thumbnail(folder, kit.thumbnail_top, kit.thumbnail_highlight, background,
                               grade=grade, size=THUMBNAIL_SIZE[video_format], dim=not stickman)
    (folder / "posting.json").write_text(json.dumps(kit.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "posting.md").write_text(to_markdown(kit), encoding="utf-8")
    return kit, jpg


def rebuild_posting_kit(folder: Path, post_language: str | None = None, gemini: Gemini | None = None) -> PostingKit:
    """Make the posting kit + thumbnail again for a finished video (e.g. after Gemini was busy),
    from the files saved with it. The video itself is not re-rendered."""
    from app.render.graphics import GraphicSpec

    script = (folder / "script.txt").read_text(encoding="utf-8").strip()
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    rows = json.loads((folder / "scenes.json").read_text(encoding="utf-8"))
    from app.pipeline.scenes import Scene

    scenes = [Scene(**r["scene"]) for r in rows]
    plans, assets = [], []
    for r in rows:
        plan = dict(r["plan"])
        plan["graphic"] = GraphicSpec.from_dict(plan.get("graphic"))
        plans.append(ScenePlan(**plan))
        asset = dict(r["asset"])
        asset["graphic"] = GraphicSpec.from_dict(asset.get("graphic"))
        assets.append(SceneAsset(**asset))
    video_format = meta.get("format", "short")
    intro_len = float(theme().get("branding", {}).get("intro_seconds", 1.0)) if meta.get("options", {}).get("intro") else 0.0
    gemini = gemini if gemini is not None else Gemini.from_settings()
    kit, _ = write_posting_kit(folder, script, post_language or meta.get("post_language") or "hinglish", gemini,
                               video_format, float(meta.get("duration") or 0), scenes, plans, assets, intro_len,
                               meta.get("visual_style", "cinematic"))
    return kit


MIN_FREE_GB = {"short": 1.0, "long": 3.0}


class DiskSpaceError(OSError):
    pass


def check_disk_space(folder: Path, video_format: str = "short") -> None:
    """Fail early with a clear message instead of halfway through a render."""
    import shutil

    free_gb = shutil.disk_usage(folder).free / 1e9
    need = MIN_FREE_GB.get(video_format, 1.0)
    if free_gb < need:
        raise DiskSpaceError(f"Only {free_gb:.1f} GB free on this disk; a {video_format} video needs about "
                             f"{need:.0f} GB while it's being made. Delete old videos in the Library or free up space.")


def chapter_segments(scenes, plans: list[ScenePlan], intro_len: float,
                     min_seconds: float = 30.0) -> list[tuple[float, str, str]]:
    """YouTube chapters for long videos: (start in video seconds, narration, fallback title) per chapter.
    Scenes are merged into chapters of at least ``min_seconds`` (YouTube needs ≥ 3 chapters of ≥ 10 s)."""
    if not scenes:
        return []
    total = scenes[-1].end
    target = max(min_seconds, total / 10)  # aim for about 5-10 chapters
    groups: list[list[int]] = [[]]
    for i, sc in enumerate(scenes):
        groups[-1].append(i)
        if scenes[groups[-1][-1]].end - scenes[groups[-1][0]].start >= target and i < len(scenes) - 1:
            groups.append([])
    if groups[-1] == [] or (len(groups) > 1 and scenes[groups[-1][-1]].end - scenes[groups[-1][0]].start < 10):
        tail = groups.pop()
        groups[-1].extend(tail)
    if len(groups) < 3:
        return []
    by_id = {p.scene_id: p for p in plans}
    out = []
    for g in groups:
        first = scenes[g[0]]
        text = " ".join(scenes[i].text for i in g)
        title = by_id[first.id].graphic.headline if first.id in by_id else ""
        out.append((first.start + (intro_len if g[0] else 0.0), text, title))
    return out


def _thumbnail_photo(assets: list[SceneAsset]) -> SceneAsset | None:
    """Background for the thumbnail: the user's own image, a photo of the person, a library photo, an AI image."""
    images = [a for a in assets if a.kind == "image" and a.path]
    for source in ("upload", "wikimedia", "openverse", "pollinations"):  # a real face makes the best thumbnail
        for a in images:
            if a.source == source:
                return a
    return images[0] if images else None


def _stickman_thumbnail(folder: Path, assets: list[SceneAsset], size: tuple[int, int]) -> Path | None:
    """A stickman scene drawn at thumbnail size (the liveliest early one, without its label: the
    thumbnail has its own big text)."""
    from app.render.stickman import StickSpec, still

    scenes = [a for a in assets if a.kind == "stickman"]
    if not scenes:
        return None
    lively = ("celebrate", "shocked", "hold_up", "point", "present", "run", "carry", "throw")
    early = scenes[: max(5, len(scenes) // 2)]
    pick = (next((a for a in early if any(p.get("place") == "chase" for p in a.stick.get("props", []))), None)
            or next((a for a in early if a.stick.get("pose") in lively), scenes[0]))
    spec = StickSpec.from_dict({**pick.stick, "label": ""})
    path = folder / "thumbnail_scene.png"
    still(spec, size, thumbnail=True).save(path)
    return path


def _sound_effects(scenes, assets, track: SceneTrack, intro_len: float, content: float,
                   outro_len: float) -> list[SfxEvent]:
    """Where sound effects go: impact on the intro, whoosh on cuts, pops on graphic beats,
    a riser into a closing question, and a whoosh + pop for the outro."""
    events: list[SfxEvent] = []
    if intro_len:
        events.append(SfxEvent(0.0, "impact"))
        events.append(SfxEvent(intro_len, "whoosh", gain_db=-3, variant=2))
    for i, scene in enumerate(scenes[1:], start=1):
        at = intro_len + scene.start
        asset = assets[i]
        if i == len(scenes) - 1 and asset.kind == "graphic" and asset.graphic.template == "question":
            events.append(SfxEvent(at, "riser", gain_db=-4))
            events.append(SfxEvent(at, "impact", gain_db=-8))
        else:
            events.append(SfxEvent(at, "whoosh", gain_db=-2, variant=i))
    events += [SfxEvent(intro_len + t, kind, gain_db=-6) for t, kind in track.graphic_events()]
    if outro_len:
        events.append(SfxEvent(intro_len + content, "whoosh", gain_db=-2, variant=1))
        events.append(SfxEvent(intro_len + content + 0.3, "pop", gain_db=-3))
    return sorted(events, key=lambda e: e.at)
