"""Posting kit: everything to copy into YouTube Studio and Instagram for one video.

Gemini writes the text in the chosen language. Code then enforces YouTube's rules
and our own: titles ≤ 100 characters with at most one emoji, 3–5 hashtags, tags
within the 500-character field, and no number that isn't in the script, so nothing
misleading reaches the title, thumbnail or description. Without Gemini, an offline
template version is used.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field

from app.brand import theme
from app.pipeline.planner import _numbers
from app.pipeline.transliterate import rule_based
from app.services.gemini import Gemini
from app.services.http import ServiceError

log = logging.getLogger(__name__)

LANGUAGES = {
    "hinglish": "Roman Hinglish: Hindi written in English letters, English words as they are "
                "(e.g. 'MrBeast itna bada YouTuber kaise bana? 🤯'). This is how most Indian creators write.",
    "hindi": "Hindi in Devanagari script, keeping English words in English letters, exactly like the script "
             "(e.g. 'MrBeast इतना बड़ा YouTuber कैसे बना? 🤯').",
    "mixed": "Title, pinned comment, Instagram caption and thumbnail text in Roman Hinglish. The description "
             "starts with 2 lines of Roman Hinglish, followed by 1 short English summary line for search.",
}

TITLE_MAX = 100
TAGS_MAX_CHARS = 500
HASHTAGS_MAX = 5
IG_HASHTAGS_MAX = 15
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️]")
_HASHTAG_CLEAN = re.compile(r"[^\wऀ-ॿ]+")


@dataclass
class PostingKit:
    language: str
    titles: list[str]
    description: str
    hashtags: list[str]
    tags: list[str]
    pinned_comment: str
    instagram_caption: str
    thumbnail_top: str
    thumbnail_highlight: str
    source: str = "offline"  # "gemini" or "offline"
    checklist: list[str] = field(default_factory=list)
    video_format: str = "short"
    chapters: list[dict] = field(default_factory=list)  # [{"start": seconds, "title": str}] (long videos)

    @property
    def tags_text(self) -> str:
        return ", ".join(self.tags)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["tags_text"] = self.tags_text
        return d


# ---------- cleaning / rules ----------

def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().strip('"“”')


def clean_title(title: str, script: str) -> str | None:
    """Apply YouTube + channel rules; None if the title is unusable (empty or has made-up numbers)."""
    t = _one_line(title)
    t = re.sub(r"(?:^|\s)#\S+", "", t).strip()  # hashtags belong in the description
    emojis = _EMOJI.findall(t)
    if len(emojis) > 1:  # keep only the first emoji
        first = t.find(emojis[0]) + len(emojis[0])
        t = t[:first] + _EMOJI.sub("", t[first:])
        t = re.sub(r"\s+", " ", t).strip()
    if len(t) > TITLE_MAX:
        t = t[:TITLE_MAX].rsplit(" ", 1)[0].rstrip(" ,.-:")
    if not t or _numbers(t) - _numbers(script):
        return None
    if t.isupper() and len(t) > 12:  # ALL-CAPS titles look spammy
        t = t.capitalize()
    return t


def clean_hashtags(tags: list[str], required: list[str], limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in [*required, *tags]:
        body = _HASHTAG_CLEAN.sub("", str(raw).lstrip("#"))
        if not body or body.isdigit():
            continue
        key = body.casefold()
        if key not in seen:
            seen.add(key)
            out.append("#" + body)
    return out[:limit]


def clean_tags(tags: list[str], max_chars: int = TAGS_MAX_CHARS) -> list[str]:
    """Unique tags that fit YouTube's tag field (tags with spaces count 2 extra for quotes; commas count)."""
    out: list[str] = []
    seen: set[str] = set()
    used = 0
    for raw in tags:
        tag = _one_line(str(raw).replace("#", "").replace(",", " "))[:100]
        key = tag.casefold()
        if not tag or key in seen:
            continue
        cost = len(tag) + (2 if " " in tag else 0) + (1 if out else 0)
        if used + cost > max_chars:
            continue
        seen.add(key)
        out.append(tag)
        used += cost
    return out


def _short_words(text: str, n: int) -> str:
    return " ".join(_one_line(text).split()[:n])


def _safe_thumb_text(text: str, script: str, fallback: str) -> str:
    t = _short_words(_EMOJI.sub("", text), 4).strip(" ,.;:।-")
    return t if t and not (_numbers(t) - _numbers(script)) else fallback


def _footer(hashtags: list[str]) -> str:
    cfg = theme().get("posting", {})
    lines = [line for line in cfg.get("description_footer", []) if line]
    tagline = theme().get("tagline", "")
    parts = []
    if lines:
        parts.append("\n".join(lines))
    if tagline:
        parts.append(f"{theme().get('channel_name', '')} · {tagline}".strip(" ·"))
    parts.append(" ".join(hashtags))
    return "\n\n".join(parts)


def _finish_description(body: str, hashtags: list[str], chapters: list[dict] | None = None) -> str:
    body = re.sub(r"(?m)^\s*(#\S+\s*)+$", "", body or "").strip()  # hashtags go in our footer only
    if chapters:
        body += "\n\n" + chapters_text(chapters)
    return (body + "\n\n" + _footer(hashtags)).strip()[:4900]


def _stamp(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def chapters_text(chapters: list[dict]) -> str:
    return "\n".join(f"{_stamp(c['start'])} {c['title']}" for c in chapters)


def checklist(language: str, used_ai_images: bool, video_format: str = "short", duration: float = 0.0,
              cartoon: bool = False) -> list[str]:
    cfg = theme().get("posting", {})
    ai = ("AI use (altered or synthetic content): **No** is typical for this video: stick-figure cartoons, a "
          "synthetic narrator voice and code-made music aren't realistic depictions of real people or events. "
          "Choose Yes if you add realistic AI footage of real people, places or events." if cartoon else
          "AI use (altered or synthetic content): **Yes**, because this video contains AI-generated images of "
          "realistic scenes." if used_ai_images else
          "AI use (altered or synthetic content): **No** is typical for this video: a synthetic narrator "
          "voice, free photos, code-made graphics and music aren't realistic depictions of real people or events. "
          "Choose Yes if you add realistic AI footage of real people, places or events.")
    items = [
        f"Category: {cfg.get('category', 'Entertainment')}",
        "Audience: No, it's not made for kids",
        ai,
        f"Video language: {'Hindi' if language != 'english' else 'English'}",
    ]
    if video_format == "long":
        items += [
            "Thumbnail: YouTube Studio → Content → Videos → open the video → Thumbnail → Upload file → "
            "thumbnail.jpg (1280×720; needs a verified channel)",
            "Subtitles: YouTube Studio → Subtitles → open the video → Add language → Hindi → Add → "
            "Upload file → With timing → captions.srt",
            "Chapters are already in the description (they start at 0:00)",
        ]
        if duration > 15 * 60:
            items.append("This video is longer than 15 minutes: uploading it needs a verified YouTube account")
    else:
        items.append("Thumbnail (Shorts): YouTube Studio on a computer → Content → Shorts → open the Short → "
                     "Thumbnail → Upload file → thumbnail.jpg (needs a verified channel)")
    items.append("After publishing: post the pinned comment from the channel account and pin it")
    return items


# ---------- Gemini ----------

_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "titles": {"type": "ARRAY", "items": {"type": "STRING"}},
        "description": {"type": "STRING"},
        "hashtags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "pinned_comment": {"type": "STRING"},
        "instagram_caption": {"type": "STRING"},
        "instagram_hashtags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "thumbnail_top": {"type": "STRING"},
        "thumbnail_highlight": {"type": "STRING"},
        "chapter_titles": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["titles", "description", "hashtags", "tags", "pinned_comment", "instagram_caption",
                 "instagram_hashtags", "thumbnail_top", "thumbnail_highlight"],
}


def _prompt(script: str, language: str, video_format: str = "short",
            segments: list[str] | None = None) -> tuple[str, str]:
    channel = theme().get("channel_name", "VOIDRUSH")
    kind = "YouTube Shorts" if video_format == "short" else "long-form YouTube video"
    system = f"""You write {kind} metadata for {channel} ("{theme().get('tagline', '')}"), a faceless Hindi channel about internet culture, YouTubers, streamers, viral trends and interesting stories. Audience: young Indian viewers.

Language for all viewer-facing text: {LANGUAGES[language]}

Write:
- titles: 3 different options, each under 70 characters, a curiosity hook that is TRUE to the script, at most 1 emoji, no hashtags, not ALL CAPS.
- description: 2-3 short hook lines about the video, then a one-line call to follow the channel. No hashtags (they are added separately).
- hashtags: 4-6 relevant hashtags (no spaces). Do not include #Shorts.
- tags: 12-18 search keywords mixing English and Hinglish (e.g. "mrbeast story in hindi", "youtuber facts"), lowercase.
- pinned_comment: one friendly question that makes viewers reply, with 1 emoji.
- instagram_caption: 2-4 short lines for Instagram Reels with a call to follow, no hashtags.
- instagram_hashtags: 10-15 hashtags for Instagram (no spaces).
- thumbnail_top: 1-3 bold words naming the main subject (e.g. the creator's name). thumbnail_highlight: 1-3 words that complete the hook (shown in purple, e.g. "kaise bana?"). Both must be filled.

- chapter_titles: if chapter segments are given below, one 2-5 word title per segment, in order (otherwise an empty list).

Rules: NEVER invent facts, numbers, dates or claims that aren't in the script. No misleading clickbait. Creator names from the script are fine."""
    prompt = f"Script of the video:\n{script}"
    if segments:
        prompt += "\n\nChapter segments (write one title each):\n" + "\n".join(
            f"{i + 1}. {seg[:300]}" for i, seg in enumerate(segments))
    return prompt, system


def _from_gemini(gemini: Gemini, script: str, language: str, video_format: str = "short",
                 segments: list[str] | None = None) -> dict:
    prompt, system = _prompt(script, language, video_format, segments)
    return gemini.generate_json(prompt, _SCHEMA, system=system, temperature=0.8)


# ---------- offline ----------

_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9']+")
_DEFAULT_TAGS = ["voidrush", "internet stories hindi", "youtube shorts hindi", "viral story", "facts in hindi",
                 "youtuber story", "internet culture", "hindi shorts"]


def _sentences(script: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[।.!?])\s+", script) if s.strip()]


def _to_language(text: str, language: str) -> str:
    if language == "hindi":
        return text
    return " ".join(rule_based(w) for w in text.split())


def _offline(script: str, language: str) -> dict:
    sents = _sentences(script) or [script]
    latin = [w for w in _LATIN.findall(script) if len(w) > 2]
    question = next((s for s in reversed(sents) if s.endswith("?")), "")
    hook = _short_words(sents[0], 9)
    titles = [hook + " 🤯", question or hook, (" ".join(dict.fromkeys(latin[:2])) + " की पूरी कहानी") if latin else hook]
    return {
        "titles": [_to_language(t, language) for t in titles],
        "description": _to_language(" ".join(sents[:2]), language) + "\n\n" +
                       _to_language("पूरी कहानी इस Short में 👆 ऐसी और stories के लिए Follow करो!", language),
        "hashtags": [w for w in dict.fromkeys(latin)][:4],
        "tags": [w.lower() for w in dict.fromkeys(latin)] + _DEFAULT_TAGS,
        "pinned_comment": _to_language(question or "आपकी राय comments में बताओ", language) + " 👇",
        "instagram_caption": _to_language(hook, language) + "\n" +
                             _to_language("ऐसी और stories के लिए Follow करो!", language),
        "instagram_hashtags": [*latin[:5], "Reels", "Hindi", "Viral", "InternetCulture"],
        "thumbnail_top": _to_language(_short_words(hook, 3), language),
        "thumbnail_highlight": "?" if question else "",
    }


# ---------- language enforcement ----------

_DEVA = re.compile(r"[\u0900-\u097F]")


def _romanize(text: str) -> str:
    """Hindi words → Roman Hinglish (rule-based), keeping English words, emoji and punctuation."""
    if not _DEVA.search(text or ""):
        return text
    text = text.replace("॥", ".").replace("।", ".")
    return re.sub(r"[\u0900-\u097F]+(?:[-\u0900-\u097F]+)*", lambda m: rule_based(m.group(0)), text)


def _enforce_language(data: dict, language: str) -> dict:
    """Gemini sometimes ignores the requested script; Hinglish fields must not contain Devanagari."""
    if language == "hindi":
        return data
    fields = ["titles", "pinned_comment", "instagram_caption", "thumbnail_top", "thumbnail_highlight", "chapter_titles"]
    if language == "hinglish":
        fields.append("description")
    out = dict(data)
    for f in fields:
        v = out.get(f)
        if isinstance(v, list):
            out[f] = [_romanize(str(x)) for x in v]
        elif isinstance(v, str):
            out[f] = _romanize(v)
    return out


# ---------- build ----------

def make_posting_kit(script: str, language: str = "hinglish", gemini: Gemini | None = None,
                     used_ai_images: bool = False, video_format: str = "short",
                     chapter_segments: list[tuple[float, str, str]] | None = None, duration: float = 0.0,
                     cartoon: bool = False) -> PostingKit:
    """``chapter_segments``: (start seconds, narration text, fallback title) per chapter, long videos only."""
    if language not in LANGUAGES:
        raise ValueError(f"language must be one of {list(LANGUAGES)}")
    segments = chapter_segments or []
    data, source = None, "offline"
    if gemini:
        try:
            data, source = _from_gemini(gemini, script, language, video_format, [t for _, t, _ in segments]), "gemini"
        except ServiceError as e:
            log.warning("Gemini posting kit failed, using the offline version: %s", e)
    if data is None:
        data = _offline(script, language)
    data = _enforce_language(data, language)
    fallback = _enforce_language(_offline(script, language), language)
    cfg = theme().get("posting", {})

    titles = [t for t in (clean_title(x, script) for x in data.get("titles", [])) if t]
    for t in fallback["titles"]:  # top up to 3 valid titles
        if len(titles) >= 3:
            break
        if (c := clean_title(t, script)) and c not in titles:
            titles.append(c)

    required = [h for h in cfg.get("hashtags", ["#Shorts"]) if video_format == "short" or h.lower() != "#shorts"]
    hashtags = clean_hashtags([h for h in data.get("hashtags", []) if video_format == "short" or
                               str(h).lstrip("#").lower() != "shorts"], required, HASHTAGS_MAX)
    names = [_one_line(t)[:60] for t in data.get("chapter_titles", []) or []]
    chapters = []
    for i, (start, _text, fallback_title) in enumerate(segments):
        title = names[i] if i < len(names) and names[i] and not (_numbers(names[i]) - _numbers(script)) else fallback_title
        chapters.append({"start": 0.0 if i == 0 else round(start, 1), "title": title or f"Part {i + 1}"})
    tags = clean_tags([*data.get("tags", []), *cfg.get("tags", [])] or fallback["tags"])
    ig_tags = clean_hashtags(data.get("instagram_hashtags", []), cfg.get("instagram_hashtags", []), IG_HASHTAGS_MAX)
    pinned = _one_line(data.get("pinned_comment") or fallback["pinned_comment"])[:500]
    caption = (str(data.get("instagram_caption") or fallback["instagram_caption"]).strip()
               + "\n.\n" + " ".join(ig_tags))[:2200]
    top = _safe_thumb_text(data.get("thumbnail_top", ""), script, _safe_thumb_text(fallback["thumbnail_top"], script, ""))
    highlight = _safe_thumb_text(data.get("thumbnail_highlight", ""), script, "")
    if not top:
        top = _short_words(_EMOJI.sub("", titles[0]), 3) if titles else theme().get("channel_name", "VOIDRUSH")
        highlight = ""
    if not highlight and len(top.split()) >= 2 and len(top.split()[-1]) >= 4:
        top, highlight = top.rsplit(" ", 1)  # the purple pill makes the thumbnail pop, but never for a filler word

    return PostingKit(
        language=language, titles=titles,
        description=_finish_description(str(data.get("description") or fallback["description"]), hashtags, chapters),
        hashtags=hashtags, tags=tags, pinned_comment=pinned, instagram_caption=caption,
        thumbnail_top=top, thumbnail_highlight=highlight, source=source,
        checklist=checklist(language, used_ai_images, video_format, duration, cartoon),
        video_format=video_format, chapters=chapters,
    )


def to_markdown(kit: PostingKit) -> str:
    """A copy-paste friendly text version (the web page in Phase 6 gets copy buttons)."""
    titles = "\n".join(f"{i}. {t}" for i, t in enumerate(kit.titles, 1))
    srt = "\n\n## Subtitles\n`captions.srt`: upload it in YouTube Studio → Subtitles." if kit.video_format == "long" else ""
    checklist_md = "\n".join(f"- {c}" for c in kit.checklist)
    return f"""# Posting kit

## Title (pick one, max 100 characters)
{titles}

## Description
```
{kit.description}
```

## Tags (YouTube Studio → Show more → Tags)
```
{kit.tags_text}
```

## Pinned comment
```
{kit.pinned_comment}
```

## Instagram Reels caption
```
{kit.instagram_caption}
```

## Thumbnail
`thumbnail.jpg` ({"1280×720" if kit.video_format == "long" else "1080×1920"}). Text: "{kit.thumbnail_top} {kit.thumbnail_highlight}".{srt}

## YouTube Studio checklist
{checklist_md}
"""
