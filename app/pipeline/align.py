"""Match script words (with their punctuation) to the TTS word timings.

Edge TTS reports spoken words without punctuation, sometimes splitting a script
token in two (e.g. hyphenated words). Captions should show the script as written,
so we walk both lists in order and give each script token a start/end time.
Tokens the TTS skipped get times interpolated from their neighbours.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass

from app.pipeline.tts import Word

# Punctuation after which a caption group should end; the first set also ends a sentence.
_SENTENCE_CHARS = set("।॥.?!")
_BREAK_CHARS = _SENTENCE_CHARS | set(",;:…—–-")
# Characters stripped from the edges of a displayed caption word ("?" and "!" are kept).
_STRIP_CHARS = "\"'“”‘’«»()[]{}<>.,;:।॥…—–-*_#"
_LOOKAHEAD = 4  # how far ahead in the TTS words to look for a match
_MAX_SPLIT = 4  # how many TTS words one script token may be split into


@dataclass
class CaptionWord:
    text: str  # as displayed
    start: float
    end: float
    break_after: bool = False  # sentence/clause ends after this word
    sentence_end: bool = False  # a full sentence ends after this word

    def to_dict(self) -> dict:
        return asdict(self)


def clean_script(text: str) -> str:
    """Normalize a pasted script: NFC, straight whitespace, no stray markdown."""
    text = unicodedata.normalize("NFC", text)
    text = text.replace("​", "").replace("﻿", "")
    text = re.sub(r"[*_#`]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFC", s).casefold()
    return "".join(ch for ch in s if unicodedata.category(ch)[0] in "LMN")


def _tokens(script: str) -> list[tuple[str, bool, bool]]:
    """Split into (display text, break_after, sentence_end). Pure-punctuation tokens mark the previous word."""
    out: list[tuple[str, bool, bool]] = []
    for raw in script.split():
        display = raw.strip(_STRIP_CHARS)
        last = raw.rstrip("\"'“”‘’)»")[-1:]
        brk, sent = last in _BREAK_CHARS, last in _SENTENCE_CHARS
        if not _norm(display):
            if out and brk:
                prev = out[-1]
                out[-1] = (prev[0], True, prev[2] or sent)
            continue
        out.append((display, brk, sent))
    return out


def align(script: str, words: list[Word], audio_duration: float) -> list[CaptionWord]:
    tokens = _tokens(clean_script(script))
    spoken = [(_norm(w.text), w) for w in words]
    times: list[tuple[float, float] | None] = []
    j = 0
    for display, _, _ in tokens:
        key = _norm(display)
        found = None
        for k in range(j, min(j + _LOOKAHEAD, len(spoken))):
            # one TTS word, or several TTS words that join up to this token
            joined = ""
            for m in range(k, min(k + _MAX_SPLIT, len(spoken))):
                joined += spoken[m][0]
                if joined == key:
                    found = (k, m)
                    break
                if not key.startswith(joined):
                    break
            if found:
                break
        if found:
            k, m = found
            times.append((spoken[k][1].start, spoken[m][1].end))
            j = m + 1
        else:
            times.append(None)

    _interpolate(times, audio_duration)
    return [CaptionWord(d, s, e, brk, sent) for (d, brk, sent), (s, e) in zip(tokens, times)]  # type: ignore[misc]


def _interpolate(times: list[tuple[float, float] | None], audio_duration: float) -> None:
    """Fill ``None`` runs by spreading them evenly between the surrounding known words."""
    i = 0
    n = len(times)
    while i < n:
        if times[i] is not None:
            i += 1
            continue
        run_start = i
        while i < n and times[i] is None:
            i += 1
        left = times[run_start - 1][1] if run_start > 0 else 0.0  # type: ignore[index]
        right = times[i][0] if i < n else audio_duration  # type: ignore[index]
        right = max(right, left)
        step = (right - left) / (i - run_start)
        for k in range(run_start, i):
            s = left + step * (k - run_start)
            times[k] = (s, s + step)
