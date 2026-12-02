"""Tighten the voiceover: shorten the long silences Edge TTS leaves between sentences.

Edge TTS pauses about a second after every sentence. Even, slow gaps are a big part of
what makes AI narration sound artificial. We shorten every pause longer than
``max_pause`` down to ``max_pause``, cutting only where the audio is actually silent
(so no syllable is clipped), and shift the word timings to match.
"""

from __future__ import annotations

import wave
from dataclasses import replace
from pathlib import Path

import numpy as np

from app.audio.mixer import decode_mono
from app.audio.synth import SR
from app.pipeline.tts import Word

FRAME = SR // 100  # 10 ms analysis frames
FADE = int(0.006 * SR)  # tiny fade at each cut so it never clicks


def _frame_rms(audio: np.ndarray) -> np.ndarray:
    n = len(audio) // FRAME
    if n == 0:
        return np.zeros(0)
    return np.sqrt(np.mean(audio[: n * FRAME].reshape(n, FRAME).astype(np.float64) ** 2, axis=1))


def _quiet_span(rms: np.ndarray, a: float, b: float, threshold: float) -> tuple[float, float] | None:
    """Longest run of quiet 10 ms frames between times a and b (seconds), or None."""
    fa, fb = max(0, int(a * 100)), min(len(rms), int(b * 100))
    best, start = None, None
    for f in range(fa, fb + 1):
        quiet = f < fb and rms[f] < threshold
        if quiet and start is None:
            start = f
        elif not quiet and start is not None:
            if best is None or f - start > best[1] - best[0]:
                best = (start, f)
            start = None
    return (best[0] / 100, best[1] / 100) if best else None


def tighten_pauses(
    audio_path: Path,
    words: list[Word],
    out_path: Path,
    max_pause: float = 0.35,
    lead: float = 0.08,
    tail: float = 0.25,
) -> tuple[list[Word], float]:
    """Write a tightened mono WAV to ``out_path``. Returns (shifted word timings, seconds removed).

    Also trims silence before the first word to ``lead`` and after the last word to ``tail``.
    """
    audio = decode_mono(audio_path)
    if not words or len(audio) == 0:
        out_path.write_bytes(b"")
        raise ValueError("no audio or no word timings to tighten")
    rms = _frame_rms(audio)
    voiced = rms[rms > np.percentile(rms, 40)]
    threshold = 0.08 * float(np.median(voiced)) if len(voiced) else 1e-3  # well below speech level

    cuts: list[tuple[float, float]] = []  # (start, end) seconds to remove, in order
    first = words[0].start
    if first > lead:
        span = _quiet_span(rms, 0.0, first, threshold)
        if span and span[0] <= 0.02:  # silence from the very start
            cuts.append((0.0, max(0.0, min(span[1], first) - lead)))
    for cur, nxt in zip(words, words[1:]):
        gap = nxt.start - cur.end
        if gap <= max_pause:
            continue
        span = _quiet_span(rms, cur.end, nxt.start, threshold)
        if not span:
            continue
        quiet = span[1] - span[0]
        remove = min(gap - max_pause, quiet - 0.04)  # keep 20 ms of real silence on both sides of the cut
        if remove > 0.05:
            mid = (span[0] + span[1]) / 2
            cuts.append((mid - remove / 2, mid + remove / 2))
    end_of_speech = words[-1].end
    total = len(audio) / SR
    if total - end_of_speech > tail:
        span = _quiet_span(rms, end_of_speech, total, threshold)
        if span and span[1] >= total - 0.02:
            cuts.append((max(span[0], end_of_speech) + tail, total))

    # Assemble the kept pieces with short fades at every join
    pieces, pos = [], 0
    for a, b in cuts:
        ia, ib = int(a * SR), int(b * SR)
        if ia > pos:
            pieces.append(audio[pos:ia].copy())
        pos = max(pos, ib)
    pieces.append(audio[pos:].copy())
    for i, p in enumerate(pieces):
        n = min(FADE, len(p) // 2)
        if n and i > 0:
            p[:n] *= np.linspace(0, 1, n, dtype=p.dtype)
        if n and i < len(pieces) - 1:
            p[-n:] *= np.linspace(1, 0, n, dtype=p.dtype)
    out = np.concatenate(pieces) if pieces else audio

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(out, -1, 1) * 32767).astype("<i2").tobytes())

    def shift(t: float) -> float:
        removed = 0.0
        for a, b in cuts:
            if t >= b:
                removed += b - a
            elif t > a:  # inside a cut (shouldn't happen for word times): snap to the cut
                removed += t - a
        return t - removed

    new_words = [replace(w, start=shift(w.start), end=shift(w.end)) for w in words]
    return new_words, sum(b - a for a, b in cuts)
