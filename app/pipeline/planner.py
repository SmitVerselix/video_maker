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
from typing import TYPE_CHECKING

from app.pipeline.scenes import Scene
from app.render.graphics import TEMPLATES, GraphicSpec
from app.render.icons import available_icons
from app.render.backdrops import SETTINGS, TIMES
from app.render.stickman import EXPRESSIONS, POSES, SECOND, StickSpec

if TYPE_CHECKING:
    from app.pipeline.dialogue import SceneStory
    from app.pipeline.screenplay import Screenplay
from app.services.gemini import Gemini, GeminiImage, load_image
from app.services.http import ServiceError

log = logging.getLogger(__name__)

VISUAL_TYPES = ("photo", "graphic", "upload", "stock_video", "ai_image", "stickman")
# "cinematic": the VOIDRUSH look (photos, motion graphics, the user's clips).
# "stickman": every scene is a code-drawn stick-figure cartoon (the Stickman tab).
VISUAL_STYLES = ("cinematic", "stickman")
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
    stick: dict = field(default_factory=dict)  # StickSpec for "stickman" scenes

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


def allowed_visuals(has_uploads: bool, has_stock: bool, ai_budget: int, style: str = "cinematic") -> list[str]:
    if style == "stickman":
        return ["stickman"]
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
    style: str = "cinematic",
    screenplay: Screenplay | None = None,
    stories: list[SceneStory] | None = None,
) -> list[ScenePlan]:
    """``screenplay`` / ``stories`` (stickman only): the script's cast, and per scene its direction,
    timed dialogue and on-screen text."""
    if style not in VISUAL_STYLES:
        raise ValueError(f"style must be one of {VISUAL_STYLES}")
    if style == "stickman":
        if gemini:
            try:
                return _gemini_stickman_plan(gemini, scenes, script, screenplay, stories)
            except ServiceError as e:
                log.warning("Gemini planning failed, using the offline stickman plan: %s", e)
        return offline_stickman_plan(scenes, script, screenplay, stories)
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


# ---------- stickman plan ----------

_PLACE_HELP = ('"hand" (held; with hold_up it is raised high, with carry it is held in front, with sit_desk it is on '
               'the desk, with throw it flies away), "above" (floating over the head: an idea, a feeling, an alert), '
               '"thought" (in a thought bubble: what the figure thinks or wants), "left" / "right" (big, standing on the '
               'ground beside the figure; with point/present use "right"), "chase" (an object or animal with little '
               'legs running after the figure: use with the run pose)')


def _stickman_system(icons: list[str], screenplay: Screenplay | None = None) -> str:
    poses = "\n".join(f'- "{k}": {v}' for k, v in POSES.items())
    settings = "\n".join(f'  - "{k}": {v}' for k, v in SETTINGS.items())
    choose = f"""For every scene choose:
- pose, one of:
{poses}
- expression: {", ".join(EXPRESSIONS)}.
- props: 0-2 objects, each an icon from: {", ".join(icons)}.
  place: {_PLACE_HELP}.
  motion: "shake" for something ringing, buzzing or vibrating (an alarm, a phone), otherwise "none".
- second: "none", "friend" (a second stick figure on the left) or "crowd" (small cheering figures: fans, an audience). With "friend", also give second_pose and second_expression.
- setting: the background, one of:
{settings}
- time: {", ".join(TIMES)} (night for sleeping, stars, late; evening for sunsets)."""
    if screenplay:
        cast = "; ".join(f"{c.name} ({c.kind}{', ' + c.gender if c.kind == 'person' else ''})" for c in screenplay.cast)
        return f"""You draw an animated stick-figure cartoon from a screenplay: simple black stick figures on white paper. The main figure in every scene is {screenplay.main}. Cast: {cast}.

Each scene comes with its DIRECTION (what happens: draw exactly that), the dialogue (who says what: it sets the mood and expressions) and any on-screen text (shown automatically: don't repeat it).

{choose}
- friend: when another person from the cast is in the scene (talking, or named in the direction), set second "friend" and friend to their cast name; otherwise "".
- Objects or animals from the cast that act are props: an alarm ringing is an alarm icon with motion "shake"; an alarm that grows legs and chases is place "chase" with the run pose.
- label: always "".
- person: always "".

Setting: where the scene happens, from the direction AND what the characters say (a talk about an exam is a classroom, "wake up" is a bedroom, "chai piyogi?" at work is the office). Keep the same setting and time scene after scene until the story clearly moves somewhere else (running out of the house is the street).
Rules: follow the directions closely and keep the story easy to read; sleeping uses "sleep", throwing uses "throw" with the thrown object as the "hand" prop (it flies away), running away or being chased uses "run".
Keep continuity between scenes: a figure stays where the story left them until the script says otherwise (still in bed and sleepy when the alarm rings and he answers "5 more minutes"; still holding something until it is thrown or dropped). Figures can talk in any pose."""
    return f"""You are the director of VOIDRUSH stick-figure Shorts: a faceless Hindi YouTube channel about internet culture, YouTubers, streamers and viral stories, told with simple black stick figures on white paper. Every scene shows the same main stick figure acting out what the narration says.

{choose}
- label: big text above the scene, ONLY for a key number, amount or 1-3 punchy words from the narration (about one scene in three; otherwise ""). Write it in the same language and script as the narration. Never invent numbers: every number in a label must appear in the script.
- person: the real creator, person or group the scene is about, written exactly as in the script, or "".
- friend: "".

Setting: a place that fits what is said (a creator filming: studio; awards, records, fame: stage; money and business: office; going viral, fans, the city: street; nature, travel: park or beach); "plain" for abstract facts. Change it only when the topic moves, not every scene.
Rules: tell the story visually and vary it: never the same pose 3 scenes in a row, mix poses, expressions and props. Questions to the viewer suit think/shrug with a "help" prop in a thought bubble. Money suits attach_money/paid/savings, success suits celebrate/hold_up with emoji_events, fans suit crowd."""


def _stickman_schema(icons: list[str]) -> dict:
    return {
        "type": "OBJECT",
        "properties": {"scenes": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {
                "id": {"type": "INTEGER"},
                "pose": {"type": "STRING", "enum": list(POSES)},
                "expression": {"type": "STRING", "enum": list(EXPRESSIONS)},
                # icons, places and the friend's pose are listed in the instructions and checked by StickSpec:
                # spelling every list out here makes the schema too branchy for the smaller Gemini models
                "props": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
                    "icon": {"type": "STRING"},
                    "place": {"type": "STRING"},
                    "motion": {"type": "STRING"},
                }, "required": ["icon", "place"]}},
                "second": {"type": "STRING", "enum": list(SECOND)},
                "second_pose": {"type": "STRING"},
                "second_expression": {"type": "STRING"},
                "friend": {"type": "STRING"},
                "setting": {"type": "STRING", "enum": list(SETTINGS)},
                "time": {"type": "STRING", "enum": list(TIMES)},
                "label": {"type": "STRING"},
                "person": {"type": "STRING"},
            },
            "required": ["id", "pose", "expression", "props", "second", "setting", "time", "label"],
        }}},
        "required": ["scenes"],
    }


def _stick_plan(s: Scene, spec: StickSpec, fb: ScenePlan, script: str, source: str, person: str = "") -> ScenePlan:
    if spec.label and invented_numbers(GraphicSpec("headline", headline=spec.label), script):
        log.info("Scene %s: label had numbers not in the script; dropped", s.id)
        spec.label = ""
    graphic = GraphicSpec("headline", headline=spec.label) if spec.label else fb.graphic
    return ScenePlan(s.id, "stickman", fb.search_query, "", graphic, source=source, person=person,
                     stick=spec.to_dict())


def _cast_story(spec: StickSpec, story: SceneStory, sp: Screenplay, friend: str = "") -> StickSpec:
    """Fit a scene drawing to the screenplay: the script's on-screen text is the label, the person
    talking to the hero stands beside them, everyone talking moves their mouth, and each keeps their look."""
    main = sp.main
    people = {c.name for c in sp.cast if c.kind == "person"}
    friend = friend if friend in people and friend != main else ""
    speakers = [ln.speaker for ln in story.lines if ln.speaker in people and ln.speaker != main]
    if speakers and friend not in speakers:
        friend = speakers[0]  # whoever talks in this scene must be on screen
    if not friend and spec.second != "crowd":  # someone named in the scene is in it ("Sorry Priya...")
        said = " ".join([story.direction or ""] + [ln.text for ln in story.lines]).casefold()
        friend = next((n for n in people if n != main and n.casefold() in said), "")
    if friend:
        spec.second = "friend"
    elif spec.second == "friend" and len(people) < 2:
        spec.second = "none"  # nobody else in the story
    spec.label = story.on_screen
    who = {main: "main", friend: "friend"} if friend else {main: "main"}
    spec.talk = [[ln.start, ln.end, who[ln.speaker]] for ln in story.lines if ln.speaker in who]
    main_char, friend_char = sp.character(main), sp.character(friend) if friend else None
    spec.look = main_char.look if main_char else "plain"
    spec.second_look = friend_char.look if friend_char else ("cap" if spec.look == "plain" else "plain")
    return StickSpec.from_dict(spec.to_dict())


_GETS_UP = re.compile(r"\b(wakes?|woke|awake|gets? up|got up|jumps?|stands?|out of bed|runs?|running|walks?|throws?|"
                      r"leaves?|goes|went|dances?|sits?|उठ|भाग)", re.I)
_STAYS = ("talk", "stand", "shocked", "angry", "sad", "think", "shrug")


def _continuity(plans: list[ScenePlan], stories: list[SceneStory]) -> None:
    """A sleeping figure stays in bed (talking sleepily if it speaks) until a direction gets it up."""
    asleep = False
    for plan, story in zip(plans, stories):
        pose = plan.stick.get("pose")
        if pose == "sleep":
            asleep = True
        elif asleep and pose in _STAYS and not _GETS_UP.search(story.direction or ""):
            plan.stick = StickSpec.from_dict({**plan.stick, "pose": "sleep"}).to_dict()
        else:
            asleep = False


def _story_prompt(s: Scene, story: SceneStory) -> str:
    parts = [f"{s.id} | {s.duration:.1f}s | direction: {story.direction or '(none)'}"]
    parts += [f"{ln.speaker}: {ln.text}" for ln in story.lines]
    if story.on_screen:
        parts.append(f"on-screen text: {story.on_screen}")
    return " | ".join(parts)


def _gemini_stickman_plan(gemini: Gemini, scenes: list[Scene], script: str, screenplay: Screenplay | None = None,
                          stories: list[SceneStory] | None = None) -> list[ScenePlan]:
    icons = available_icons()
    story_mode = bool(screenplay and stories and len(stories) == len(scenes))
    by_id: dict = {}
    batches = [scenes[i:i + BATCH] for i in range(0, len(scenes), BATCH)]
    for b, batch in enumerate(batches):
        lines = [f"Full script:\n{script}\n"]
        if len(batches) > 1:
            lines.append(f"This is part {b + 1} of {len(batches)} of a long video: plan only these scenes.")
        if story_mode:
            lines.append("Scenes (id | seconds | direction | dialogue | on-screen text):")
            lines += [_story_prompt(s, stories[s.id]) for s in batch]
        else:
            lines.append("Scenes (id | seconds | narration):")
            lines += [f"{s.id} | {s.duration:.1f}s | {s.text}" for s in batch]
        data = gemini.generate_json("\n".join(lines), _stickman_schema(icons),
                                    system=_stickman_system(icons, screenplay if story_mode else None),
                                    temperature=0.6 if story_mode else 0.8)
        valid = {s.id for s in batch}
        by_id.update({item.get("id"): item for item in data.get("scenes", []) if item.get("id") in valid})
    fallback = {p.scene_id: p for p in offline_stickman_plan(scenes, script, screenplay, stories)}
    script_key = _name_key(script)
    plans = []
    for s in scenes:
        item, fb = by_id.get(s.id), fallback[s.id]
        if not item:
            plans.append(fb)
            continue
        spec = StickSpec.from_dict({k: item.get(k) for k in ("pose", "expression", "props", "second", "second_pose",
                                                             "second_expression", "label", "setting", "time")})
        if story_mode:
            spec = _cast_story(spec, stories[s.id], screenplay, clean_name(item.get("friend")))
            plans.append(_stick_plan(s, spec, fb, script, "gemini"))
        else:
            plans.append(_stick_plan(s, spec, fb, script, "gemini", _valid_person(item.get("person"), script_key)))
    if story_mode:
        _continuity(plans, stories)
    return plans


def clean_name(name) -> str:
    return " ".join(str(name or "").split())


# Offline screenplay scenes: read the direction for a pose, a mood and props.
_STORY_POSES = [  # (pattern, pose), first match wins
    (r"\b(sleep|asleep|sleeping|nap|snor|bed ?time|dream)", "sleep"),
    (r"\b(throw|throws|threw|toss|fling|smash)", "throw"),
    (r"\b(run|runs|running|ran|chase|chases|chasing|escape|flee|rush)", "run"),
    (r"\b(walk|walks|walking|goes to|enters)", "walk"),
    (r"\b(dance|dances|dancing)", "dance"),
    (r"\b(celebrat|wins|won|jump|jumps|yay)", "celebrate"),
    (r"\b(laptop|computer|desk|typing|studies|study|work)", "sit_desk"),
    (r"\b(wave|waves|hello|hi\b|bye)", "wave"),
    (r"\b(think|thinks|thinking|wonder|confused|idea)", "think"),
    (r"\b(point|points|look at|shows)", "point"),
    (r"\b(shrug|who knows)", "shrug"),
    (r"\b(angry|furious|mad|shout|yell)", "angry"),
    (r"\b(shock|shocked|surprise|unexpected|scared|afraid|screams?)", "shocked"),
    (r"\b(sad|cry|cries|crying|upset|alone)", "sad"),
]
_STORY_MOODS = [
    (r"\b(peaceful|calm|sleep)", "sleepy"), (r"\b(angry|furious|mad|annoy)", "angry"),
    (r"\b(shock|surprise|unexpected|scared|afraid|bro|why|chas)", "shocked"), (r"\b(sad|cry|upset)", "sad"),
    (r"\b(happy|laugh|joy|win|excited|yay)", "big_smile"), (r"\b(think|wonder|idea)", "thinking"),
]
_STORY_ICONS = [
    (r"\b(alarm|clock)", "alarm"), (r"\b(phone|call|mobile)", "smartphone"), (r"\b(laptop|computer)", "computer"),
    (r"\b(money|cash|rich|salary)", "attach_money"), (r"\b(coffee|tea|chai)", "coffee"),
    (r"\b(pizza|burger|food|eat|hungry)", "fastfood"), (r"\b(cake|birthday)", "cake"), (r"\b(car|drive)", "directions_car"),
    (r"\b(book|study|exam)", "menu_book"), (r"\b(dog|cat|pet)", "pets"), (r"\b(home|house)", "home"),
    (r"\b(idea)", "lightbulb"), (r"\b(love|heart|crush)", "favorite"), (r"\b(fire|burn)", "local_fire_department"),
    (r"\b(trophy|win|won)", "emoji_events"), (r"\b(video|youtube|subscribe)", "smart_display"),
]


_STORY_SETTINGS = [  # (pattern, setting), first match wins
    (r"\b(bed|bedroom|sleep|asleep|wake|wakes|woke|pillow|सो|बिस्तर)", "bedroom"),
    (r"\b(office|boss|report|meeting|desk|laptop|work|job|salary|ऑफिस|बॉस)", "office"),
    (r"\b(class|classroom|school|teacher|exam|homework|student|स्कूल|क्लास|टीचर)", "classroom"),
    (r"\b(kitchen|cook|cooking|food|eat|breakfast|dinner|fridge|chai|tea|maggi|खाना|रसोई)", "kitchen"),
    (r"\b(shop|store|market|buy|bought|shopkeeper|mall|दुकान)", "shop"),
    (r"\b(stage|award|show|speech|audience|concert|perform)", "stage"),
    (r"\b(video|youtube|camera|record|subscribe|stream|vlog|creator)", "studio"),
    (r"\b(beach|sea|ocean|sand|waves)", "beach"),
    (r"\b(park|garden|tree|grass|picnic|walk in|countryside|village|गांव)", "park"),
    (r"\b(street|road|outside|city|traffic|bus|car|runs away|run away|chas(e|es|ed|ing))", "street"),
    (r"\b(home|house|sofa|tv|living room|घर)", "living_room"),
]


def _offline_setting(story: SceneStory, previous: str) -> tuple[str, str]:
    text = " ".join([story.direction] + [ln.text for ln in story.lines]).casefold()
    setting = next((st for pat, st in _STORY_SETTINGS if re.search(pat, text)), previous or "plain")
    time = "night" if re.search(r"\b(night|dark|midnight|stars|sleeping|asleep|रात)", text) else (
        "evening" if re.search(r"\b(evening|sunset|शाम)", text) else "day")
    return setting, time


def _offline_story_spec(story: SceneStory, sp: Screenplay) -> StickSpec:
    text = " ".join([story.direction] + [ln.text for ln in story.lines]).casefold()
    direction = story.direction.casefold()
    pose = next((p for pat, p in _STORY_POSES if re.search(pat, direction)), None)
    pose = pose or next((p for pat, p in _STORY_POSES if re.search(pat, text)), None)
    main_talks = any(ln.speaker == sp.main for ln in story.lines)
    pose = pose or ("talk" if main_talks else "stand")
    if pose in ("angry", "shocked", "sad"):  # moods, not poses of their own in the drawing set
        pose = {"angry": "angry", "shocked": "shocked", "sad": "sad"}[pose]
    expression = next((e for pat, e in _STORY_MOODS if re.search(pat, text)), "happy")
    if expression == "sleepy" and pose != "sleep":
        expression = "happy"
    props: list[dict] = []
    for pat, icon in _STORY_ICONS:
        if re.search(pat, text) and len(props) < 1:
            place = "hand"
            motion = "shake" if re.search(r"\b(ring|rings|ringing|buzz|vibrat|beep)", text) else "none"
            if re.search(r"\b(chase|chases|chasing|legs|after (him|her))", text):
                place, pose = "chase", "run"
            elif pose == "sleep" or motion == "shake":
                place = "right"
            elif pose in ("point", "present"):
                place = "right"
            props.append({"icon": icon, "place": place, "motion": motion})
    return StickSpec(pose, expression, props)


# Offline stickman scenes: a varied rotation; questions think, numbers get a label.
_STICK_ROTATION = [
    ("talk", "happy", [{"icon": "lightbulb", "place": "above"}]),
    ("point", "smirk", [{"icon": "smart_display", "place": "right"}]),
    ("wave", "big_smile", []),
    ("present", "happy", [{"icon": "trending_up", "place": "right"}]),
    ("walk", "happy", []),
    ("shocked", "shocked", [{"icon": "bolt", "place": "above"}]),
    ("sit_desk", "neutral", [{"icon": "computer", "place": "hand"}]),
    ("celebrate", "big_smile", []),
    ("shrug", "neutral", []),
    ("run", "smirk", []),
]


def offline_stickman_plan(scenes: list[Scene], script: str = "", screenplay: Screenplay | None = None,
                          stories: list[SceneStory] | None = None) -> list[ScenePlan]:
    story_mode = bool(screenplay and stories and len(stories) == len(scenes))
    plans = []
    place = ""
    for s in scenes:
        if story_mode:
            fb = ScenePlan(s.id, "stickman", _GENERIC_QUERIES[s.id % len(_GENERIC_QUERIES)], "",
                           GraphicSpec("headline", headline=_short(s.text, 4) or "VOIDRUSH"))
            spec = _offline_story_spec(stories[s.id], screenplay)
            spec.setting, spec.time = _offline_setting(stories[s.id], place)
            place = spec.setting
            spec = _cast_story(spec, stories[s.id], screenplay)
            plans.append(_stick_plan(s, spec, fb, script, "offline"))
            if s is scenes[-1]:
                _continuity(plans, stories)
            continue
        latin = [w for w in _LATIN_WORD.findall(s.text) if w.lower() not in _STOP]
        graphic = _offline_graphic(s, latin)
        fb = ScenePlan(s.id, "stickman", _GENERIC_QUERIES[s.id % len(_GENERIC_QUERIES)], "", graphic)
        if graphic.template == "question":
            spec = StickSpec("think", "thinking", [{"icon": "help", "place": "thought"}])
        elif graphic.template == "stat":
            spec = StickSpec("hold_up", "big_smile", [], label=graphic.number)
        else:
            pose, expression, props = _STICK_ROTATION[s.id % len(_STICK_ROTATION)]
            spec = StickSpec(pose, expression, [dict(p) for p in props])
        plans.append(_stick_plan(s, spec, fb, script or s.text, "offline"))
    return plans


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
