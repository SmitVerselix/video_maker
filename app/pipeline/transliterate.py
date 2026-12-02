"""Devanagari → Roman Hinglish for captions ("कैसे बना?" → "kaise bana?").

Gemini gives the most natural spellings. The offline rule-based fallback
handles the cases where Gemini isn't configured or fails, word by word, so
caption timings never change.
"""

from __future__ import annotations

import logging
import re
import unicodedata

from app.services.gemini import Gemini
from app.services.http import ServiceError

log = logging.getLogger(__name__)

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")

# Spellings Indian creators actually use for very common words.
COMMON = {
    "है": "hai", "हैं": "hain", "में": "mein", "मैं": "main", "नहीं": "nahi", "यह": "yeh", "वह": "woh",
    "ये": "ye", "वो": "wo", "कि": "ki", "की": "ki", "के": "ke", "को": "ko", "से": "se", "ने": "ne",
    "क्या": "kya", "और": "aur", "भी": "bhi", "तो": "to", "था": "tha", "थी": "thi", "थे": "the",
    "हो": "ho", "कर": "kar", "एक": "ek", "लोग": "log", "अब": "ab", "सब": "sab", "कुछ": "kuch",
    "बहुत": "bahut", "सिर्फ": "sirf", "लेकिन": "lekin", "आज": "aaj", "साथ": "saath", "बात": "baat",
    "कोई": "koi", "क्यों": "kyun", "कैसे": "kaise", "कौन": "kaun", "कहाँ": "kahan", "कहां": "kahan",
    "जब": "jab", "तब": "tab", "पर": "par", "या": "ya", "हम": "hum", "तुम": "tum", "आप": "aap",
    "उनका": "unka", "उनकी": "unki", "उनके": "unke", "उन्होंने": "unhone", "इस": "is", "उस": "us",
    "दुनिया": "duniya", "सवाल": "sawaal", "वीडियो": "video", "जवाब": "jawaab", "हां": "haan", "हाँ": "haan",
}

_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh",
    "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d",
    "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r",
    "ल": "l", "ळ": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}
# Hinglish writes ड़/ढ़ as d/dh ("bada", "chhodna"), not r/rh.
_NUKTA = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "ड": "d", "ढ": "dh", "फ": "f", "य": "y"}
_VOWELS = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e", "ऐ": "ai",
           "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e"}
_MATRAS = {"ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai",
           "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e"}
_DIGITS = {chr(0x0966 + i): str(i) for i in range(10)}
_VIRAMA, _NUKTA_SIGN, _ANUSVARA, _CHANDRA, _VISARGA = "्", "़", "ं", "ँ", "ः"
_INHERENT = "a*"  # placeholder for a deletable schwa


def _syllables(word: str) -> list[list[str]]:
    """Units of [consonant(s), vowel, nasal/extra]; vowel may be the inherent schwa."""
    units: list[list[str]] = []
    i, n = 0, len(word)
    while i < n:
        ch = word[i]
        if ch in _CONS:
            cons = _NUKTA.get(ch, _CONS[ch]) if i + 1 < n and word[i + 1] == _NUKTA_SIGN else _CONS[ch]
            i += 2 if i + 1 < n and word[i + 1] == _NUKTA_SIGN else 1
            if i < n and word[i] == _VIRAMA:
                # ज्ञ is pronounced "gy"
                if ch == "ज" and i + 1 < n and word[i + 1] == "ञ":
                    cons, i = "gy", i + 2  # fall through to read the vowel sign after ञ
                else:
                    units.append([cons, "", ""])
                    i += 1
                    continue
            vowel = _INHERENT
            if i < n and word[i] in _MATRAS:
                vowel = _MATRAS[word[i]]
                i += 1
            units.append([cons, vowel, ""])
        elif ch in _VOWELS:
            units.append(["", _VOWELS[ch], ""])
            i += 1
        elif ch in (_ANUSVARA, _CHANDRA):
            if units:
                units[-1][2] += "n"
            i += 1
        elif ch == _VISARGA:
            if units:
                units[-1][2] += "h"
            i += 1
        elif ch in _DIGITS:
            units.append([_DIGITS[ch], "", ""])
            i += 1
        else:
            units.append([ch, "", ""])
            i += 1
    return units


def _delete_schwas(units: list[list[str]]) -> None:
    """Hindi drops some inherent 'a' sounds: word-finally, and in V C _a_ C V contexts."""
    has_vowel = [bool(u[1]) for u in units]
    if len(units) > 1 and units[-1][1] == _INHERENT and not units[-1][2]:
        units[-1][1] = ""
        has_vowel[-1] = False
    for k in range(len(units) - 2, 0, -1):
        if units[k][1] != _INHERENT or units[k][2] or not units[k][0]:
            continue
        prev_vowel = has_vowel[k - 1]
        nxt = units[k + 1]
        if prev_vowel and nxt[0] and has_vowel[k + 1]:
            units[k][1] = ""
            has_vowel[k] = False


def rule_based(word: str) -> str:
    """Transliterate one word with spelling rules (offline fallback)."""
    word = unicodedata.normalize("NFC", word)
    key = word.rstrip("?!")
    tail = word[len(key):]
    if key in COMMON:
        return COMMON[key] + tail
    if not _DEVANAGARI.search(key):
        return word

    # Hyphenated words (अलग-अलग) are transliterated part by part.
    parts = re.split(r"([^ऀ-ॿ]+)", key)
    return "".join(_word(p) if _DEVANAGARI.search(p) else p for p in parts) + tail


def _word(word: str) -> str:
    if word in COMMON:
        return COMMON[word]
    units = _syllables(word)
    _delete_schwas(units)
    vowel_count = sum(1 for u in units if u[1])
    out = []
    for idx, (cons, vowel, extra) in enumerate(units):
        if vowel == _INHERENT:
            vowel = "a"
        is_last_vowel = all(not u[1] for u in units[idx + 1:])
        if vowel == "aa" and vowel_count > 1 and (is_last_vowel or vowel_count > 2):
            vowel = "a"  # "bana", "kahani" (but "naam", "baat", "jaanti")
        elif vowel == "ee":
            vowel = "i"
        elif vowel == "oo" and is_last_vowel:
            vowel = "u"
        if extra.startswith("n") and idx + 1 < len(units) and units[idx + 1][0][:1] in ("p", "b", "m"):
            extra = "m" + extra[1:]
        out.append(cons + vowel + extra)
    return "".join(out)


def to_roman(words: list[str], gemini: Gemini | None = None) -> list[str]:
    """Transliterate caption words one-to-one. English words stay as they are."""
    hindi = sorted({w for w in words if _DEVANAGARI.search(w)})
    mapping: dict[str, str] = {}
    if gemini and hindi:
        for i in range(0, len(hindi), MAP_BATCH):
            try:
                mapping.update(_gemini_map(gemini, hindi[i:i + MAP_BATCH]))
            except ServiceError as e:  # that batch falls back to the rules, word by word
                log.warning("Gemini transliteration failed, using rules: %s", e)
    out = []
    for w in words:
        if not _DEVANAGARI.search(w):
            out.append(w)
            continue
        roman = mapping.get(w, "").strip()
        out.append(roman if roman and not _DEVANAGARI.search(roman) else rule_based(w))
    return out


_SCHEMA = {
    "type": "OBJECT",
    "properties": {"words": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {"hindi": {"type": "STRING"}, "roman": {"type": "STRING"}},
        "required": ["hindi", "roman"]}}},
    "required": ["words"],
}


def _gemini_map(gemini: Gemini, hindi: list[str]) -> dict[str, str]:
    prompt = (
        "Transliterate each Hindi word into Roman Hinglish exactly as popular Indian YouTubers "
        "write it in captions (e.g. कैसे→kaise, नहीं→nahi, में→mein, बड़ा→bada, कहानी→kahani, "
        "दुनिया→duniya). Lowercase, no diacritics, no translation. Keep any trailing ? or !. "
        "Return every word in the list once.\n\nWords:\n" + "\n".join(hindi)
    )
    data = gemini.generate_json(prompt, _SCHEMA, temperature=0.2)
    return {item["hindi"]: item["roman"] for item in data.get("words", []) if item.get("hindi")}


MAP_BATCH = 200  # words per Gemini call (long scripts have many unique words)
