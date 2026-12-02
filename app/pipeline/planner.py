"""Decide what each scene shows: stock video, AI image, graphic card or the user's upload.

Gemini plans the whole video at once (so visuals vary and fit the story). Every
scene always gets a stock query, an image prompt and a headline, so any source
can stand in if the planned one fails. Without Gemini, a simple offline plan is used.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from app.pipeline.scenes import Scene
from app.services.gemini import Gemini, GeminiImage, load_image
from app.services.http import ServiceError

log = logging.getLogger(__name__)

VISUAL_TYPES = ("stock_video", "ai_image", "graphic", "upload")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}

IMAGE_STYLE = ("cinematic, dramatic dark lighting with purple and magenta neon accents, "
               "vertical composition, highly detailed, no text, no logos, no watermark")


@dataclass
class ScenePlan:
    scene_id: int
    visual: str  # one of VISUAL_TYPES
    stock_query: str
    image_prompt: str
    headline: str
    upload: str | None = None  # path of the user's file when visual == "upload"
    source: str = "offline"  # "gemini" or "offline"

    def to_dict(self) -> dict:
        return asdict(self)


SYSTEM = """You are the visual director for VOIDRUSH, a faceless Hindi YouTube Shorts channel about internet culture, YouTubers, streamers, viral trends and interesting stories. Look: dark, cinematic, purple/magenta neon accents.

For every scene choose ONE visual:
- "stock_video": real-world footage a free stock site (Pexels/Pixabay) would have: people filming, gaming setups, crowds, cities, money, phones, laptops, studios, nature, sports.
- "ai_image": abstract, futuristic, historical or story moments stock can't show.
- "graphic": a big on-screen headline, for numbers, stats, records, quiz clues, direct questions to the viewer, or a list item.
- "upload": one of the user's uploaded files, if it fits the scene. Use each upload at most once and try to use every upload somewhere it fits.

Rules:
- Vary visuals: never more than 2 scenes in a row of the same type. Roughly 50-60% stock_video, 20-30% ai_image, 10-20% graphic (uploads replace some of these).
- ALWAYS fill stock_query, image_prompt and headline for every scene. They are fallbacks.
- stock_query: 2-4 plain English words describing generic footage. NEVER names of real people, YouTubers, brands or logos.
- image_prompt: one English sentence describing the image. NEVER real or famous people (use anonymous silhouettes instead), no text, no logos.
- headline: at most 4 words, the key word/number/question of the scene, in the same language and script the scene is written in.
- upload_index: the upload's index for "upload" scenes, otherwise -1."""

SCHEMA = {
    "type": "OBJECT",
    "properties": {"scenes": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {
            "id": {"type": "INTEGER"},
            "visual": {"type": "STRING", "enum": list(VISUAL_TYPES)},
            "stock_query": {"type": "STRING"},
            "image_prompt": {"type": "STRING"},
            "headline": {"type": "STRING"},
            "upload_index": {"type": "INTEGER"},
        },
        "required": ["id", "visual", "stock_query", "image_prompt", "headline", "upload_index"],
    }}},
    "required": ["scenes"],
}


def plan_scenes(
    scenes: list[Scene],
    script: str,
    uploads: list[Path] | None = None,
    gemini: Gemini | None = None,
) -> list[ScenePlan]:
    uploads = uploads or []
    if gemini:
        try:
            return _gemini_plan(gemini, scenes, script, uploads)
        except ServiceError as e:
            log.warning("Gemini planning failed, using the offline plan: %s", e)
    return offline_plan(scenes, uploads)


def _upload_preview(path: Path) -> GeminiImage | None:
    try:
        if path.suffix.lower() in IMAGE_EXTS:
            return load_image(path)
        if path.suffix.lower() in VIDEO_EXTS:
            from app.render.media_frames import video_thumbnail

            return load_image(video_thumbnail(path))
    except Exception as e:  # noqa: BLE001 - a preview is optional
        log.warning("No preview for upload %s: %s", path.name, e)
    return None


def _gemini_plan(gemini: Gemini, scenes: list[Scene], script: str, uploads: list[Path]) -> list[ScenePlan]:
    lines = [f"Full script:\n{script}\n", "Scenes (id | seconds | narration):"]
    lines += [f"{s.id} | {s.duration:.1f}s | {s.text}" for s in scenes]
    images: list[GeminiImage] = []
    if uploads:
        lines.append("\nUser uploads (index | file name | kind). Their preview images follow in the same order:")
        for i, p in enumerate(uploads):
            kind = "video" if p.suffix.lower() in VIDEO_EXTS else "image"
            lines.append(f"{i} | {p.name} | {kind}")
            if (img := _upload_preview(p)) is not None:
                images.append(img)
    else:
        lines.append("\nThere are no user uploads; never choose \"upload\".")

    data = gemini.generate_json("\n".join(lines), SCHEMA, system=SYSTEM, images=images, temperature=0.8)
    by_id = {item.get("id"): item for item in data.get("scenes", [])}
    fallback = {p.scene_id: p for p in offline_plan(scenes, [])}
    plans: list[ScenePlan] = []
    used_uploads: set[int] = set()
    for s in scenes:
        item = by_id.get(s.id)
        fb = fallback[s.id]
        if not item:
            plans.append(fb)
            continue
        visual = item.get("visual") if item.get("visual") in VISUAL_TYPES else fb.visual
        upload = None
        idx = item.get("upload_index", -1)
        if visual == "upload":
            if isinstance(idx, int) and 0 <= idx < len(uploads) and idx not in used_uploads:
                upload = str(uploads[idx])
                used_uploads.add(idx)
            else:
                visual = "stock_video"
        prompt = (item.get("image_prompt") or "").strip() or fb.image_prompt
        plans.append(ScenePlan(
            scene_id=s.id, visual=visual,
            stock_query=(item.get("stock_query") or "").strip() or fb.stock_query,
            image_prompt=f"{prompt.rstrip('.')}, {IMAGE_STYLE}",
            headline=_short_headline(item.get("headline") or fb.headline),
            upload=upload, source="gemini",
        ))
    _place_unused_uploads(plans, uploads, used_uploads)
    return plans


def _place_unused_uploads(plans: list[ScenePlan], uploads: list[Path], used: set[int]) -> None:
    """The user asked for their uploads to be used; put leftovers on remaining non-upload scenes."""
    free = [p for p in plans if p.visual != "upload"]
    for i, path in enumerate(uploads):
        if i in used or not free:
            continue
        target = free.pop(0)
        target.visual, target.upload = "upload", str(path)


# ---------- offline plan ----------

_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'\-]+")
_STOP = {"the", "and", "or", "a", "an", "of", "to", "in", "on", "is", "it", "this", "that", "for", "with",
         "you", "your", "his", "her", "their", "be", "was", "are"}


def _short_headline(text: str, max_words: int = 4) -> str:
    return " ".join(text.replace("\n", " ").split()[:max_words]).strip(" ,।.")


# Offline AI prompts never use script words: the script may name real people, and an
# image generator must not be asked to depict them. These fit the VOIDRUSH niche.
_GENERIC_PROMPTS = [
    "a glowing smartphone screen full of video thumbnails in a dark room",
    "an empty creator studio with ring light, camera and gaming chair",
    "an anonymous silhouette watching a giant wall of screens",
    "abstract glowing digital network of connected video icons",
    "a gaming setup with keyboard and monitors in a dark room",
    "a huge cheering crowd in a dark arena seen from behind, stage lights",
    "a play button trophy glowing on a dark pedestal",
    "a city at night seen through a rainy window, glowing billboards",
]


def _offline_headline(text: str, latin: list[str]) -> str:
    """One key phrase, not a copy of the captions: a number, else English words, else the longest word
    (long Hindi words are usually the meaningful ones, e.g. खासियत, शुरुआत)."""
    numbers = re.findall(r"\d[\d,.]*", text)
    if numbers:
        return numbers[0]
    if latin:
        return " ".join(latin[:2])
    words = [w.strip("?!,.।") for w in text.split()]
    return max(words, key=len) if words else "VOIDRUSH"


def offline_plan(scenes: list[Scene], uploads: list[Path]) -> list[ScenePlan]:
    """No Gemini: search stock with the scene's English words, alternate with AI images and graphics."""
    plans = []
    for s in scenes:
        latin = [w for w in _LATIN_WORD.findall(s.text) if w.lower() not in _STOP]
        query = " ".join(latin[:3]) or "dark abstract technology"
        prompt = f"{_GENERIC_PROMPTS[s.id % len(_GENERIC_PROMPTS)]}, {IMAGE_STYLE}"
        if s.text.rstrip().endswith("?") or any(ch.isdigit() for ch in s.text):
            visual = "graphic"
        elif s.id % 3 == 2:
            visual = "ai_image"
        else:
            visual = "stock_video" if latin else "ai_image"
        plans.append(ScenePlan(s.id, visual, query, prompt, _offline_headline(s.text, latin)))
    _place_unused_uploads(plans, uploads, set())
    return plans
