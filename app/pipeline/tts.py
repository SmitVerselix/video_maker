"""Voiceover with Microsoft Edge TTS (free, no API key) + word timestamps.

Edge TTS is an unofficial free endpoint, so everything voice-related stays in this
module. Swapping engines later only touches this file.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import edge_tts

VOICES = {
    "hi-IN-MadhurNeural": "Madhur (Hindi, male)",
    "hi-IN-SwaraNeural": "Swara (Hindi, female)",
}
DEFAULT_VOICE = "hi-IN-MadhurNeural"

_TICKS_PER_SECOND = 10_000_000  # Edge reports offsets in 100-ns units


@dataclass
class Word:
    text: str
    start: float  # seconds
    end: float  # seconds

    def to_dict(self) -> dict:
        return asdict(self)


async def synthesize_async(
    text: str,
    out_path: str | Path,
    voice: str = DEFAULT_VOICE,
    rate: str = "+0%",
    pitch: str = "+0Hz",
) -> list[Word]:
    """Write an MP3 voiceover to ``out_path`` and return word-level timings."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    words: list[Word] = []
    with out_path.open("wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / _TICKS_PER_SECOND
                words.append(Word(chunk["text"], start, start + chunk["duration"] / _TICKS_PER_SECOND))
    if out_path.stat().st_size == 0:
        raise RuntimeError("Edge TTS returned no audio (network problem or voice unavailable)")
    return words


class VoiceError(RuntimeError):
    """The free voice service failed even after retries."""


def synthesize(text: str, out_path: str | Path, voice: str = DEFAULT_VOICE, rate: str = "+0%",
               attempts: int = 3, pitch: str = "+0Hz") -> list[Word]:
    """Like ``synthesize_async``, retrying the free service on network hiccups (2 s, then 6 s apart)."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            words = asyncio.run(synthesize_async(text, out_path, voice, rate, pitch))
            if words:
                return words
            last = RuntimeError("no word timings returned")
        except Exception as e:  # noqa: BLE001 - edge-tts raises many network error types
            last = e
        if attempt + 1 < attempts:
            time.sleep(2 + 4 * attempt)
    raise VoiceError(f"The Edge TTS voice service failed {attempts} times ({type(last).__name__}: {last}). "
                     "Check your internet connection and try again.") from last
