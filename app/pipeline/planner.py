"""Decide what each scene shows: a free photo, a motion graphic, the user's upload, and
optionally stock video / AI images when those are configured.

Gemini plans the whole video at once, so visuals vary and fit the story. Every scene
always gets a search query, an image prompt and a graphic spec, so any source can
stand in if the planned one fails. Without Gemini, a simple offline plan is used.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.pipeline.scenes import Scene
from app.render.graphics import TEMPLATES, GraphicSpec
from app.render.icons import available_icons
from app.services.gemini import Gemini, GeminiImage, load_image
from app.services.http import ServiceError

log = logging.getLogger(__name__)

VISUAL_TYPES = ("photo", "graphic", "upload", "stock_video", "ai_image")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}

IMAGE_STYLE = ("cinematic, dramatic dark lighting with purple and magenta neon accents, "
               "vertical composition, highly detailed, no text, no logos, no watermark")


@dataclass
class ScenePlan:
    scene_id: int
    visual: str  # one of VISUAL_TYPES
    search_query: str  # for free photos (and stock video if configured)
    image_prompt: str  # for AI images, if enabled
    graphic: GraphicSpec = field(default_factory=GraphicSpec)
    upload: str | None = None  # path of the user's file when visual == "upload"
    source: str = "offline"  # "gemini" or "offline"
    person: str = ""  # the real creator/person this scene is about (as named in the script), if any

    @property
    def headline(self) -> str:
        return self.graphic.headline

    def to_dict(self) -> dict:
        d = asdict(self)
        d["graphic"] = self.graphic.to_dict()
        return d


_VISUAL_HELP = {
    "photo": '"photo": a real photograph from a free photo library (smartphones, laptops, cameras, money, crowds, '
             'cities, gaming setups, offices, nature, sports). Libraries are small: search_query must be 1-3 COMMON '
             'English nouns, e.g. "smartphone", "concert crowd", "money", "laptop keyboard", "video camera".',
    "graphic": '"graphic": an animated motion graphic (see templates below). Best for numbers, stats, records, '
               'questions to the viewer, lists, comparisons, timelines and the hook. Aim for at least 40% graphics.',
    "upload": '"upload": one of the user\'s uploaded files, if it fits. Video uploads can be used for SEVERAL scenes '
              '(each time a different moment of the clip is shown), so use a creator\'s clip for every scene about that '
              'creator. Image uploads: at most once each. Try to use every upload somewhere it fits.',
    "stock_video": '"stock_video": real-world stock footage (same kind of search_query as photo).',
    "ai_image": '"ai_image": an AI-generated image for abstract, futuristic or story moments. Use rarely (max 2).',
}

_TEMPLATE_HELP = """Graphic templates (fill only the fields the template uses; keep text SHORT):
- "headline": headline (max 4 words) + icon.
- "stat": number (e.g. "300M+", "10 करोड़", "2012") + label (2-4 words) + icon.
- "question": headline = a short question to the viewer (max 7 words).
- "list": headline (title) + items (2-4 items, max 4 words each).
- "versus": left + right (1-3 words each), headline optional.
- "timeline": headline + items (2-4 items as "label: text", e.g. "2012: पहला video").
- "kinetic": headline = a punchy phrase (3-7 words) that appears word by word."""


def _system(visuals: list[str], icons: list[str]) -> str:
    choices = "\n".join(f"- {_VISUAL_HELP[v]}" for v in visuals)
    return f"""You are the visual director for VOIDRUSH, a faceless Hindi YouTube Shorts channel about internet culture, YouTubers, streamers, viral trends and interesting stories. Look: dark, cinematic, purple/magenta neon accents.

For every scene choose ONE visual from:
{choices}

{_TEMPLATE_HELP}
icon must be one of: {", ".join(icons)}

Rules:
- Vary visuals and graphic templates: never 3 scenes in a row of the same visual, don't repeat a template back to back, and use a mix of templates (no single template for more than a third of the graphics).
- ALWAYS fill search_query, image_prompt and graphic (template + headline at least) for EVERY scene, even when the visual is not a graphic. They are fallbacks.
- search_query and image_prompt: English. NEVER names of real people, YouTubers, brands or logos. Image prompts use anonymous silhouettes for people, no text, no logos.
- Graphic text (headline, label, items, left, right) is shown on screen: write it in the same language and script as the scene narration. Names of creators are fine on screen.
- NEVER invent facts. Every number, year, amount or statistic in a graphic must appear in the script. If the script has no number for a scene, do not use "stat" or put numbers anywhere in its graphic. Timeline labels without years from the script must be words (e.g. "शुरुआत", "फिर", "आज").
- upload_index: the upload's index for "upload" scenes, otherwise -1.
- person: the real creator, person or group the scene is mainly about, written exactly as in the script (e.g. "MrBeast", "Kai Cenat"), or "" if none. A real photo of that person is shown when one is freely available."""


def _schema(visuals: list[str], icons: list[str]) -> dict:
    return {
        "type": "OBJECT",
        "properties": {"scenes": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {
                "id": {"type": "INTEGER"},
                "visual": {"type": "STRING", "enum": visuals},
                "search_query": {"type": "STRING"},
                "image_prompt": {"type": "STRING"},
                "upload_index": {"type": "INTEGER"},
                "person": {"type": "STRING"},
                "graphic": {"type": "OBJECT", "properties": {
                    "template": {"type": "STRING", "enum": list(TEMPLATES)},
                    "headline": {"type": "STRING"},
                    "number": {"type": "STRING"},
                    "label": {"type": "STRING"},
                    "items": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "left": {"type": "STRING"},
                    "right": {"type": "STRING"},
                    "icon": {"type": "STRING", "enum": icons},
                }, "required": ["template", "headline"]},
            },
            "required": ["id", "visual", "search_query", "image_prompt", "graphic", "upload_index"],
        }}},
        "required": ["scenes"],
    }


def allowed_visuals(has_uploads: bool, has_stock: bool, ai_budget: int) -> list[str]:
    out = ["photo", "graphic"]
    if has_uploads:
        out.append("upload")
    if has_stock:
        out.append("stock_video")
    if ai_budget > 0:
        out.append("ai_image")
    return out


def plan_scenes(
    scenes: list[Scene],
    script: str,
    uploads: list[Path] | None = None,
    gemini: Gemini | None = None,
    visuals: list[str] | None = None,
) -> list[ScenePlan]:
    uploads = uploads or []
    visuals = visuals or allowed_visuals(bool(uploads), False, 0)
    if gemini:
        try:
            return _gemini_plan(gemini, scenes, script, uploads, visuals)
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


BATCH = 25  # scenes per Gemini call (long videos have 100+ scenes)


def _gemini_plan(gemini: Gemini, scenes: list[Scene], script: str, uploads: list[Path],
                 visuals: list[str]) -> list[ScenePlan]:
    icons = available_icons()
    previews = [img for p in uploads if (img := _upload_preview(p)) is not None]
    by_id: dict = {}
    batches = [scenes[i:i + BATCH] for i in range(0, len(scenes), BATCH)]
    for b, batch in enumerate(batches):
        lines = [f"Full script:\n{script}\n"]
        if len(batches) > 1:
            lines.append(f"This is part {b + 1} of {len(batches)} of a long video: plan only these scenes, "
                         "and keep the visual style varied and consistent with the rest.")
        lines.append("Scenes (id | seconds | narration):")
        lines += [f"{s.id} | {s.duration:.1f}s | {s.text}" for s in batch]
        if uploads:
            lines.append("\nUser uploads (index | file name | kind)" +
                         (". Their preview images follow in the same order:" if b == 0 else ":"))
            for i, p in enumerate(uploads):
                kind = "video" if p.suffix.lower() in VIDEO_EXTS else "image"
                lines.append(f"{i} | {p.name} | {kind}")
        data = gemini.generate_json("\n".join(lines), _schema(visuals, icons), system=_system(visuals, icons),
                                    images=previews if b == 0 else [], temperature=0.8)
        valid = {s.id for s in batch}
        by_id.update({item.get("id"): item for item in data.get("scenes", []) if item.get("id") in valid})
    fallback = {p.scene_id: p for p in offline_plan(scenes, [])}
    plans: list[ScenePlan] = []
    used_uploads: set[int] = set()
    script_key = _name_key(script)
    for s in scenes:
        item = by_id.get(s.id)
        fb = fallback[s.id]
        if not item:
            plans.append(fb)
            continue
        visual = item.get("visual") if item.get("visual") in visuals else fb.visual
        upload = None
        idx = item.get("upload_index", -1)
        if visual == "upload":
            reusable = isinstance(idx, int) and 0 <= idx < len(uploads) and uploads[idx].suffix.lower() in VIDEO_EXTS
            if isinstance(idx, int) and 0 <= idx < len(uploads) and (idx not in used_uploads or reusable):
                upload = str(uploads[idx])  # video clips may serve several scenes (different moments)
                used_uploads.add(idx)
            else:
                visual = "photo"
        graphic = GraphicSpec.from_dict(item.get("graphic"))
        if graphic.headline == "VOIDRUSH":  # Gemini left it empty
            graphic.headline = fb.graphic.headline
        if s.text.rstrip().endswith("?") and visual != "upload":
            # A question to the viewer is the call to action: always the question card.
            visual = "graphic"
            if graphic.template != "question":
                q = graphic.headline if graphic.headline.endswith("?") else fb.graphic.headline
                graphic = GraphicSpec("question", headline=q if q.endswith("?") else _question(s.text))
        if invented_numbers(graphic, script):
            log.info("Scene %s: graphic had numbers not in the script; using a plain headline", s.id)
            graphic = fb.graphic if fb.graphic.template != "stat" else GraphicSpec("headline", headline=fb.graphic.label)
        prompt = (item.get("image_prompt") or "").strip() or fb.image_prompt
        plans.append(ScenePlan(
            scene_id=s.id, visual=visual,
            search_query=(item.get("search_query") or "").strip() or fb.search_query,
            image_prompt=f"{prompt.rstrip('.')}, {IMAGE_STYLE}",
            graphic=graphic, upload=upload, source="gemini",
            person=_valid_person(item.get("person"), script_key),
        ))
    _place_unused_uploads(plans, uploads, used_uploads)
    _vary_templates(plans)
    return plans


def _name_key(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _valid_person(name, script_key: str) -> str:
    """Keep Gemini's person only if that name really appears in the script (no invented people)."""
    name = " ".join(str(name or "").split())[:60]
    key = _name_key(name)
    return name if len(key) >= 3 and key in script_key else ""


_SWAP = {"kinetic": "headline", "headline": "kinetic"}


def _vary_templates(plans: list[ScenePlan]) -> None:
    """Gemini sometimes falls into one template on long videos. When a graphic repeats the previous
    graphic's template, alternate between the two templates that only need a headline."""
    previous = None
    for p in plans:
        if p.visual != "graphic":
            continue
        t = p.graphic.template
        if t == previous and t in _SWAP:
            p.graphic.template = _SWAP[t]
            if p.graphic.template == "headline" and len(p.graphic.headline.split()) > 5:
                p.graphic.headline = " ".join(p.graphic.headline.split()[:4])
        previous = p.graphic.template


_DIGITS = re.compile(r"\d+(?:[.,]\d+)*")
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


# Numbers written as words also count ("छह creators" lets a title say "6 creators").
_NUMBER_WORDS = {
    "एक": "1", "दो": "2", "तीन": "3", "चार": "4", "पांच": "5", "पाँच": "5", "छह": "6", "छः": "6", "छे": "6",
    "सात": "7", "आठ": "8", "नौ": "9", "दस": "10", "बीस": "20", "सौ": "100", "हज़ार": "1000", "हजार": "1000",
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
    "nine": "9", "ten": "10", "twenty": "20", "hundred": "100", "thousand": "1000",
}


def _numbers(text: str) -> set[str]:
    digits = {n.replace(",", "") for n in _DIGITS.findall(text.translate(_DEVANAGARI_DIGITS))}
    words = {_NUMBER_WORDS[w] for w in re.findall(r"[\w\u0900-\u097F]+", text.lower()) if w in _NUMBER_WORDS}
    return digits | words


def invented_numbers(spec: GraphicSpec, script: str) -> set[str]:
    """Numbers shown in the graphic that don't appear anywhere in the script (made-up facts)."""
    shown = " ".join([spec.headline, spec.number, spec.label, spec.left, spec.right, *spec.items])
    return _numbers(shown) - _numbers(script)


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
# Offline photo searches rotate through niche-friendly common nouns (script words may be names).
_GENERIC_QUERIES = ["smartphone", "laptop", "video camera", "concert crowd", "city night", "gaming", "money",
                    "microphone", "computer screen", "studio light"]
_OFFLINE_ICONS = ["auto_awesome", "play_circle", "trending_up", "bolt", "visibility", "local_fire_department"]
_OFFLINE_ROTATION = ["headline", "kinetic"]
# A number, optionally followed by a magnitude unit ("10 करोड़", "300M+", "50%"), but not by an ordinary word.
_STAT = re.compile(r"\d[\d,.]*(?:\s*(?:लाख|करोड़|करोड|हज़ार|हजार|million|billion|thousand|crore|lakh)(?=[\s,.।!?]|$)|[MKB%+]+)?", re.I)


def _short(text: str, max_words: int = 4) -> str:
    return " ".join(text.replace("\n", " ").split()[:max_words]).strip(" ,।.")


def _offline_headline(text: str, latin: list[str]) -> str:
    """One key phrase, not a copy of the captions: English words if any, else the longest word
    (long Hindi words are usually the meaningful ones, e.g. खासियत, शुरुआत)."""
    if latin:
        return " ".join(latin[:2])
    words = [w.strip("?!,.।") for w in text.split()]
    return max(words, key=len) if words else "VOIDRUSH"


def _question(text: str) -> str:
    """The last question in the text, kept short enough for a card."""
    last = re.split(r"[।.!]", text.strip().rstrip("?"))[-1].split(",")[-1]
    words = last.split()
    if len(words) > 9:
        words = words[-7:]  # Hindi puts the verb last, so keep the end of the question
    return " ".join(words).strip(" ,।.?") + "?"


def _offline_graphic(s: Scene, latin: list[str]) -> GraphicSpec:
    text = s.text.strip()
    number = _STAT.search(text)
    icon = _OFFLINE_ICONS[s.id % len(_OFFLINE_ICONS)]
    if text.endswith("?"):
        return GraphicSpec("question", headline=_question(text), icon="help")
    if number:
        return GraphicSpec("stat", number=number.group(0).strip(" ,।."), label=_offline_headline(text, latin),
                           headline=_offline_headline(text, latin), icon=icon)
    template = _OFFLINE_ROTATION[s.id % len(_OFFLINE_ROTATION)]
    headline = _offline_headline(text, latin) if template == "headline" else _short(text, 5)
    return GraphicSpec(template, headline=headline, icon=icon)


def offline_plan(scenes: list[Scene], uploads: list[Path]) -> list[ScenePlan]:
    """No Gemini: alternate free photos and motion graphics; questions/numbers become graphics."""
    plans = []
    for s in scenes:
        latin = [w for w in _LATIN_WORD.findall(s.text) if w.lower() not in _STOP]
        graphic = _offline_graphic(s, latin)
        query = _GENERIC_QUERIES[s.id % len(_GENERIC_QUERIES)]
        prompt = f"{_GENERIC_PROMPTS[s.id % len(_GENERIC_PROMPTS)]}, {IMAGE_STYLE}"
        visual = "graphic" if graphic.template in ("question", "stat") or s.id % 2 == 1 else "photo"
        plans.append(ScenePlan(s.id, visual, query, prompt, graphic))
    _place_unused_uploads(plans, uploads, set())
    return plans
