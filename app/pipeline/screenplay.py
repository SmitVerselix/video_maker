"""Stickman scripts written as screenplays, in any format.

A plain voiceover script is read out as written. A screenplay has scenes, stage directions,
a narrator and characters talking, e.g.

    Scene 1: Stickman is sleeping peacefully.
    🎙️ Narrator: "Every morning, Stickman promises to wake up early!"
    Scene 2: Alarm rings loudly.
    Stickman: "Just 5 more minutes..."
    Text: "Never disrespect your alarm! 😂"

Gemini reads any layout (headings, brackets, "Name -", Hindi labels...) into scenes with
directions (shown, never spoken), spoken lines (who says what) and on-screen text. Without
Gemini a rule-based reader handles the common layouts.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import asdict, dataclass, field

from app.services.gemini import Gemini
from app.services.http import ServiceError

log = logging.getLogger(__name__)

NARRATOR = "narrator"
LANGUAGES = ("hindi", "hinglish", "english")
GENDERS = ("male", "female")
KINDS = ("person", "object", "animal")
LOOKS = ("plain", "hair", "cap", "glasses")


@dataclass
class Line:
    speaker: str  # NARRATOR or a cast name
    text: str  # the words as written (shown in the captions)
    speak: str = ""  # what the voice reads when it differs (Hinglish lines in Devanagari)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ScriptScene:
    direction: str = ""  # what we see (never spoken)
    lines: list[Line] = field(default_factory=list)
    on_screen: str = ""  # text shown big on screen (never spoken)

    def to_dict(self) -> dict:
        return {"direction": self.direction, "lines": [ln.to_dict() for ln in self.lines], "on_screen": self.on_screen}


@dataclass
class Character:
    name: str
    gender: str = "male"
    kind: str = "person"  # person | object | animal
    look: str = "plain"  # for persons: plain | hair | cap | glasses


@dataclass
class Screenplay:
    scenes: list[ScriptScene]
    cast: list[Character] = field(default_factory=list)
    language: str = "hindi"
    source: str = "offline"  # "gemini" or "offline"

    @property
    def main(self) -> str:
        """The protagonist: drawn as the main figure in every scene."""
        people = [c for c in self.cast if c.kind == "person"]
        for c in people:
            if "stick" in c.name.casefold():
                return c.name
        return people[0].name if people else (self.cast[0].name if self.cast else "")

    def character(self, name: str) -> Character | None:
        key = name.casefold()
        return next((c for c in self.cast if c.name.casefold() == key), None)

    def spoken_text(self) -> str:
        return " ".join(ln.text for s in self.scenes for ln in s.lines)

    def to_dict(self) -> dict:
        return {"language": self.language, "source": self.source, "cast": [asdict(c) for c in self.cast],
                "scenes": [s.to_dict() for s in self.scenes]}


# ---------- cleaning ----------

_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⃣]")
_QUOTES = "\"'“”‘’«»"


def clean_text(text: str) -> str:
    """Spoken/shown text: no emojis, no wrapping quotes, single spaces."""
    text = _EMOJI.sub("", unicodedata.normalize("NFC", str(text or "")))
    text = re.sub(r"[*_#`]+", "", text)
    text = " ".join(text.split()).strip()
    return text.strip(_QUOTES + " ")


# ---------- detection ----------

_HEADING = re.compile(r"^\W*(scene|seen|shot|ending|end|intro|outro|opening|hook|climax|final|सीन|दृश्य|शॉट)"
                      r"\s*[#]?\s*(\d+|[ivx]+|[a-z]+)?\s*(?:[:.)\]\-–—]\s*(.*)|\s*$)", re.I)
_ONSCREEN = re.compile(r"^\W*(on[- ]?screen(?: text)?|text|caption|title|super|overlay|टेक्स्ट)\s*[:\-–—]\s*(.*)$", re.I)
_NARRATOR = re.compile(r"^\W*(narrator|narration|voice ?over|v\.?o\.?|सूत्रधार|नैरेटर|नरेटर|वॉइसओवर)"
                       r"\s*(?:\(([^)]*)\))?\s*[:\-–—]\s*(.*)$", re.I)
# "Name: line", "Name (angrily): line" or "Name - line" (names may be Hindi: vowel signs aren't \w)
_SPEAKER = re.compile(r"^\W*([^\W\d_][\w\u0900-\u097F .'’]{0,24}?)\s*(?:\(([^)]*)\))?\s*(?:[:：]|\s[-–—])\s*(.+)$")
_BRACKETED = re.compile(r"^\s*[\[(](.+)[\])]\s*$")
_QUOTED = re.compile(r"[\"“]([^\"”]{2,})[\"”]")


def _lines(raw: str) -> list[str]:
    return [ln.strip() for ln in unicodedata.normalize("NFC", raw).splitlines() if ln.strip()]


def looks_like_screenplay(raw: str) -> bool:
    """Cheap check before asking Gemini: scene headings, speaker labels, bracketed directions or quoted lines."""
    lines = _lines(raw)
    if any(_HEADING.match(ln) or _NARRATOR.match(ln) or _BRACKETED.match(ln) for ln in lines):
        return True
    speakers = [m.group(1).strip().casefold() for ln in lines if (m := _SPEAKER.match(ln))
                and len(m.group(1).split()) <= 3]
    if len(speakers) >= 2 and (len(set(speakers)) < len(speakers) or len(set(speakers)) >= 2):
        return True
    return sum(bool(_QUOTED.search(ln)) for ln in lines) >= 2


# ---------- language ----------

_HINGLISH = {"hai", "hain", "kya", "nahi", "nahin", "bhai", "mein", "main", "ka", "ki", "ke", "ko", "ho", "yaar",
             "raha", "rahi", "tha", "thi", "aur", "kaise", "kyun", "abhi", "bas", "mera", "meri", "tum", "aap",
             "hum", "kar", "karo", "chal", "arre", "accha", "acha", "sab", "kuch", "toh", "bhi", "se", "par"}


def detect_language(text: str) -> str:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return "hindi"
    deva = sum("ऀ" <= ch <= "ॿ" for ch in letters) / len(letters)
    if deva > 0.3:
        return "hindi"
    words = re.findall(r"[a-z]+", text.casefold())
    hing = sum(w in _HINGLISH for w in words) / max(1, len(words))
    return "hinglish" if hing > 0.12 else "english"


# ---------- rule-based reader ----------

_FEMALE = re.compile(r"\b(girl|woman|lady|mom|mother|mummy|maa|sister|didi|wife|aunt|aunty|queen|she|her|"
                     r"लड़की|माँ|मां|बहन|दीदी|पत्नी)\b", re.I)
_OBJECTS = re.compile(r"\b(alarm|clock|phone|mobile|laptop|computer|tv|bed|car|bike|fridge|door|pillow|book|"
                      r"robot|ghost|monster|cup|coffee|bag|shoe|money|pizza|burger)\b", re.I)
_ANIMALS = re.compile(r"\b(dog|cat|bird|cow|monkey|lion|tiger|rat|mouse|fish|कुत्ता|बिल्ली)\b", re.I)
_LOOK_CYCLE = ("plain", "cap", "glasses", "hair")


def _character(name: str, index: int) -> Character:
    kind = "object" if _OBJECTS.search(name) else "animal" if _ANIMALS.search(name) else "person"
    gender = "female" if _FEMALE.search(name) else "male"
    look = "hair" if gender == "female" else ("plain" if index == 0 else _LOOK_CYCLE[index % 3])
    return Character(name, gender, kind, look if kind == "person" else "plain")


def parse_offline(raw: str) -> Screenplay | None:
    """Rule-based reader for the common layouts. None if the text is plain narration."""
    if not looks_like_screenplay(raw):
        return None
    scenes: list[ScriptScene] = []
    names: list[str] = []

    def scene() -> ScriptScene:
        if not scenes:
            scenes.append(ScriptScene())
        return scenes[-1]

    def add_direction(text: str) -> None:
        text = clean_text(text)
        if text:
            cur = scene()
            if cur.lines:  # new action after dialogue: a new scene
                scenes.append(ScriptScene(text))
            else:
                cur.direction = f"{cur.direction} {text}".strip()

    for ln in _lines(raw):
        if m := _HEADING.match(ln):
            scenes.append(ScriptScene())
            rest = (m.group(3) or "").strip("[](){} ")
            if rest and (q := _SPEAKER.match(rest)) and len(q.group(1).split()) <= 3 and _QUOTED.search(rest):
                ln = rest  # "Scene 2: Stickman: "Hi"" - dialogue on the heading line
            else:
                add_direction(rest)
                continue
        if m := _ONSCREEN.match(ln):
            scene().on_screen = clean_text(m.group(2))
        elif m := _NARRATOR.match(ln):
            if m.group(2):
                add_direction(m.group(2))
            if text := clean_text(m.group(3)):
                scene().lines.append(Line(NARRATOR, text))
        elif m := _BRACKETED.match(ln):
            add_direction(m.group(1))
        elif (m := _SPEAKER.match(ln)) and len(m.group(1).split()) <= 3:
            name = clean_text(m.group(1))
            if m.group(2):
                add_direction(m.group(2))
            if text := clean_text(m.group(3)):
                if name.casefold() not in [n.casefold() for n in names]:
                    names.append(name)
                name = next(n for n in names if n.casefold() == name.casefold())
                scene().lines.append(Line(name, text))
        elif quotes := _QUOTED.findall(ln):  # prose with a quote: the quote is narrated
            add_direction(_QUOTED.sub("", ln))
            for q in quotes:
                scene().lines.append(Line(NARRATOR, clean_text(q)))
        else:
            add_direction(ln)
    scenes = [s for s in scenes if s.direction or s.lines or s.on_screen]
    if not scenes or not any(s.lines for s in scenes):
        return None
    scenes = [part for sc in scenes for part in _split_long(sc)]
    cast = [_character(n, i) for i, n in enumerate(names)]
    if not any(c.kind == "person" for c in cast):  # only a narrator: the hero is whoever the directions name
        hero = re.search(r"\b(stick ?man|stick ?figure)\b", raw, re.I)
        cast.insert(0, Character(hero.group(1).title() if hero else "Stickman"))
    lang = detect_language(" ".join(ln.text for s in scenes for ln in s.lines))
    return Screenplay(scenes, cast, lang, "offline")


def _split_long(scene: ScriptScene, most: int = 3) -> list[ScriptScene]:
    """A long stretch of dialogue with no new directions: a new shot every two lines."""
    if len(scene.lines) <= most:
        return [scene]
    parts = [ScriptScene(scene.direction if i == 0 else "", scene.lines[i:i + 2]) for i in range(0, len(scene.lines), 2)]
    parts[-1].on_screen = scene.on_screen
    return parts


# ---------- Gemini reader ----------

_SYSTEM = f"""You read scripts for animated stick-figure YouTube Shorts. Scripts come in ANY format: "Scene 1:" headings or none, "Name: line", "Name - line", lines in quotes, [actions in brackets], (parentheticals), emojis like 🎙️, Hindi labels (दृश्य, सूत्रधार), numbered lists, or a story in prose with dialogue in it.

Return:
- structured: false ONLY if the text is plain narration meant to be read out as it is (no scenes, no characters talking, no stage directions). Otherwise true.
- language of the spoken words: "hindi" (Devanagari), "hinglish" (Hindi written in Roman letters) or "english".
- cast: every character who appears or speaks, except the narrator. name exactly as in the script (e.g. "Stickman", "Person 1", "Mom", "Alarm"); gender ({", ".join(GENDERS)}; for objects pick what suits the voice); kind ({", ".join(KINDS)}: a talking alarm clock is an object); look for persons ({", ".join(LOOKS)}): "hair" for women and girls, and give different people different looks so they are easy to tell apart. Put the main character first.
- scenes, in order. For each scene:
  - direction: what we SEE, in short English (actions, objects, places, feelings), from headings, brackets, parentheticals and action lines. Never spoken.
  - lines: what is SAID, in order: speaker ("{NARRATOR}" for narration/voice-over, otherwise a cast name) and text: the exact words as written, without quotes, emojis or the speaker label. Never translate, summarize, add or drop spoken words. For "hinglish" also give speak: the same words in Devanagari for a Hindi voice (English words stay English); otherwise speak is "".
  - on_screen: text meant to be SHOWN on screen ("Text:", "On-screen:", titles, captions, signs), without emojis; "" if none. Never spoken.
- A new scene starts at every scene heading, and where the action or place clearly changes. A heading with only an action has no lines. Keep every scene of the script."""


def _schema() -> dict:
    line = {"type": "OBJECT", "properties": {"speaker": {"type": "STRING"}, "text": {"type": "STRING"},
                                             "speak": {"type": "STRING"}}, "required": ["speaker", "text"]}
    return {
        "type": "OBJECT",
        "properties": {
            "structured": {"type": "BOOLEAN"},
            "language": {"type": "STRING", "enum": list(LANGUAGES)},
            "cast": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
                "name": {"type": "STRING"},
                "gender": {"type": "STRING", "enum": list(GENDERS)},
                "kind": {"type": "STRING", "enum": list(KINDS)},
                "look": {"type": "STRING", "enum": list(LOOKS)},
            }, "required": ["name", "gender", "kind", "look"]}},
            "scenes": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
                "direction": {"type": "STRING"},
                "lines": {"type": "ARRAY", "items": line},
                "on_screen": {"type": "STRING"},
            }, "required": ["direction", "lines", "on_screen"]}},
        },
        "required": ["structured", "language", "cast", "scenes"],
    }


def _from_gemini(data: dict, raw: str) -> Screenplay | None:
    if not data.get("structured"):
        return None
    cast: list[Character] = []
    for c in data.get("cast") or []:
        name = clean_text(c.get("name"))
        if not name or name.casefold() == NARRATOR or any(x.name.casefold() == name.casefold() for x in cast):
            continue
        cast.append(Character(name, c.get("gender") if c.get("gender") in GENDERS else "male",
                              c.get("kind") if c.get("kind") in KINDS else "person",
                              c.get("look") if c.get("look") in LOOKS else "plain"))
    names = {c.name.casefold(): c.name for c in cast}
    scenes = []
    for s in data.get("scenes") or []:
        lines = []
        for ln in s.get("lines") or []:
            text = clean_text(ln.get("text"))
            if not text:
                continue
            who = clean_text(ln.get("speaker")).casefold()
            if who not in names and who not in (NARRATOR, "voice over", "voiceover", "vo"):
                cast.append(_character(clean_text(ln.get("speaker")), len(cast)))  # a speaker Gemini left out
                names[who] = cast[-1].name
            speak = clean_text(ln.get("speak"))
            lines.append(Line(names.get(who, NARRATOR), text, speak if speak and speak != text else ""))
        scene = ScriptScene(clean_text(s.get("direction")), lines, clean_text(s.get("on_screen")))
        if scene.direction or scene.lines or scene.on_screen:
            scenes.append(scene)
    if not any(s.lines for s in scenes):
        return None
    if not any(c.kind == "person" for c in cast):
        cast.insert(0, Character("Stickman"))
    lang = data.get("language") if data.get("language") in LANGUAGES else detect_language(raw)
    if detect_language(" ".join(ln.text for sc in scenes for ln in sc.lines)) == "hindi":
        lang = "hindi"  # written in Devanagari, even with some English words in it
    return Screenplay(scenes, cast, lang, "gemini")


def parse_screenplay(raw: str, gemini: Gemini | None = None) -> Screenplay | None:
    """The script as scenes, directions, lines and on-screen text; None for plain narration."""
    if not looks_like_screenplay(raw):
        return None
    if gemini:
        try:
            data = gemini.generate_json(f"Script:\n{raw.strip()}", _schema(), system=_SYSTEM, temperature=0.2)
            return _from_gemini(data, raw)
        except ServiceError as e:
            log.warning("Gemini couldn't read the screenplay, using the rule-based reader: %s", e)
    return parse_offline(raw)


# ---------- voices ----------

# (voice, pitch, rate offset in %) per language and gender, most natural first.
_PALETTE = {
    "hindi": {"male": [("hi-IN-MadhurNeural", 0, 0), ("hi-IN-MadhurNeural", 14, 6), ("hi-IN-MadhurNeural", -10, -4)],
              "female": [("hi-IN-SwaraNeural", 0, 0), ("hi-IN-SwaraNeural", 12, 6), ("hi-IN-SwaraNeural", -8, -4)]},
    "english": {"male": [("en-IN-PrabhatNeural", 0, 0), ("en-US-AndrewMultilingualNeural", 0, 0),
                         ("en-US-BrianMultilingualNeural", 0, 0), ("en-IN-PrabhatNeural", 14, 6)],
                "female": [("en-IN-NeerjaNeural", 0, 0), ("en-US-AvaMultilingualNeural", 0, 0),
                           ("en-US-EmmaMultilingualNeural", 0, 0), ("en-IN-NeerjaExpressiveNeural", 0, 0)]},
}
_ENGLISH_FOR = {"hi-IN-MadhurNeural": "en-IN-PrabhatNeural", "hi-IN-SwaraNeural": "en-IN-NeerjaNeural"}


@dataclass(frozen=True)
class VoiceChoice:
    voice: str
    pitch: int = 0  # Hz
    rate: int = 0  # % on top of the video's voice speed

    def to_dict(self) -> dict:
        return asdict(self)


def assign_voices(sp: Screenplay, narrator_voice: str) -> dict[str, VoiceChoice]:
    """The narrator keeps the chosen voice (an Indian English one for English scripts); every
    character gets a different voice or pitch; objects and animals sound higher and quicker."""
    family = "english" if sp.language == "english" else "hindi"
    narrator = _ENGLISH_FOR.get(narrator_voice, narrator_voice) if family == "english" else narrator_voice
    out = {NARRATOR: VoiceChoice(narrator)}
    used = {(narrator, 0)}
    for c in sp.cast:
        options = _PALETTE[family][c.gender if c.gender in GENDERS else "male"]
        choice = next(((v, p, r) for v, p, r in options if (v, p) not in used), None)
        if choice is None:  # more characters than voices: shift the pitch further
            v, p, r = options[len(out) % len(options)]
            choice = (v, p + 6 * len(out), r)
        v, p, r = choice
        if c.kind != "person":  # a talking alarm clock or dog: cartoonish
            p, r = p + 25, r + 8
        used.add((v, p))
        out[c.name] = VoiceChoice(v, p, r)
    return out
