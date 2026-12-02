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


def _finish_description(body: str, hashtags: list[str]) -> str:
    body = re.sub(r"(?m)^\s*(#\S+\s*)+$", "", body or "").strip()  # hashtags go in our footer only
    return (body + "\n\n" + _footer(hashtags)).strip()[:4900]


def checklist(language: str, used_ai_images: bool) -> list[str]:
    cfg = theme().get("posting", {})
    ai = ("AI use (altered or synthetic content): **Yes**, because this video contains AI-generated images of "
          "realistic scenes." if used_ai_images else
          "AI use (altered or synthetic content): **No** is typical for this video: a synthetic narrator "
          "voice, free photos, code-made graphics and music aren't realistic depictions of real people or events. "
          "Choose Yes if you add realistic AI footage of real people, places or events.")
    return [
        f"Category: {cfg.get('category', 'Entertainment')}",
        "Audience: No, it's not made for kids",
        ai,
        f"Video language: {'Hindi' if language != 'english' else 'English'}",
        "Thumbnail (Shorts): YouTube Studio on a computer → Content → Shorts → open the Short → Thumbnail → "
        "Upload file → thumbnail.jpg (needs a verified channel)",
        "After publishing: post the pinned comment from the channel account and pin it",
    ]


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
    },
    "required": ["titles", "description", "hashtags", "tags", "pinned_comment", "instagram_caption",
                 "instagram_hashtags", "thumbnail_top", "thumbnail_highlight"],
}


def _prompt(script: str, language: str) -> tuple[str, str]:
    channel = theme().get("channel_name", "VOIDRUSH")
    system = f"""You write YouTube Shorts metadata for {channel} ("{theme().get('tagline', '')}"), a faceless Hindi channel about internet culture, YouTubers, streamers, viral trends and interesting stories. Audience: young Indian viewers.

Language for all viewer-facing text: {LANGUAGES[language]}

Write:
- titles: 3 different options, each under 70 characters, a curiosity hook that is TRUE to the script, at most 1 emoji, no hashtags, not ALL CAPS.
- description: 2-3 short hook lines about the video, then a one-line call to follow the channel. No hashtags (they are added separately).
- hashtags: 4-6 relevant hashtags (no spaces). Do not include #Shorts (added automatically).
- tags: 12-18 search keywords mixing English and Hinglish (e.g. "mrbeast story in hindi", "youtuber facts"), lowercase.
- pinned_comment: one friendly question that makes viewers reply, with 1 emoji.
- instagram_caption: 2-4 short lines for Instagram Reels with a call to follow, no hashtags.
- instagram_hashtags: 10-15 hashtags for Instagram (no spaces).
- thumbnail_top: 1-3 bold words for the thumbnail. thumbnail_highlight: 1-3 words that complete it (shown in purple). Both must be filled.

Rules: NEVER invent facts, numbers, dates or claims that aren't in the script. No misleading clickbait. Creator names from the script are fine."""
    return f"Script of the Short:\n{script}", system


def _from_gemini(gemini: Gemini, script: str, language: str) -> dict:
    prompt, system = _prompt(script, language)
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


# ---------- build ----------

def make_posting_kit(script: str, language: str = "hinglish", gemini: Gemini | None = None,
                     used_ai_images: bool = False) -> PostingKit:
    if language not in LANGUAGES:
        raise ValueError(f"language must be one of {list(LANGUAGES)}")
    data, source = None, "offline"
    if gemini:
        try:
            data, source = _from_gemini(gemini, script, language), "gemini"
        except ServiceError as e:
            log.warning("Gemini posting kit failed, using the offline version: %s", e)
    if data is None:
        data = _offline(script, language)
    fallback = _offline(script, language)
    cfg = theme().get("posting", {})

    titles = [t for t in (clean_title(x, script) for x in data.get("titles", [])) if t]
    for t in fallback["titles"]:  # top up to 3 valid titles
        if len(titles) >= 3:
            break
        if (c := clean_title(t, script)) and c not in titles:
            titles.append(c)

    hashtags = clean_hashtags(data.get("hashtags", []), cfg.get("hashtags", ["#Shorts"]), HASHTAGS_MAX)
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
    if not highlight and len(top.split()) >= 2:  # the purple pill makes the thumbnail pop: always fill it
        top, highlight = top.rsplit(" ", 1)

    return PostingKit(
        language=language, titles=titles,
        description=_finish_description(str(data.get("description") or fallback["description"]), hashtags),
        hashtags=hashtags, tags=tags, pinned_comment=pinned, instagram_caption=caption,
        thumbnail_top=top, thumbnail_highlight=highlight, source=source,
        checklist=checklist(language, used_ai_images),
    )


def to_markdown(kit: PostingKit) -> str:
    """A copy-paste friendly text version (the web page in Phase 6 gets copy buttons)."""
    titles = "\n".join(f"{i}. {t}" for i, t in enumerate(kit.titles, 1))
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
`thumbnail.jpg` (1080×1920). Text: "{kit.thumbnail_top} {kit.thumbnail_highlight}".

## YouTube Studio checklist
{checklist_md}
"""
