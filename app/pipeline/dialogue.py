"""Voice a screenplay line by line: each speaker in their own voice, scenes timed by what is said.

Every spoken line is synthesized on its own (narrator and characters in different voices),
its long pauses tightened, and the lines are joined with short gaps. A scene lasts as long as
its lines; a scene with no speech (just an action or on-screen text) holds for a moment.
"""

from __future__ import annotations

import re
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import numpy as np

from app.audio.mixer import decode_mono
from app.audio.synth import SR
from app.pipeline.align import CaptionWord, _tokens, align, clean_script
from app.pipeline.pauses import tighten_pauses
from app.pipeline.scenes import Scene
from app.pipeline.screenplay import Screenplay, VoiceChoice, assign_voices
from app.pipeline.tts import Word, synthesize

GAP_NEW_SPEAKER = 0.32  # seconds between two people talking
GAP_SAME_SPEAKER = 0.18
SCENE_TAIL = 0.3  # after a scene's last line, before the cut
SILENT_SCENE = 1.8  # a scene with no speech
ON_SCREEN_HOLD = 1.0  # extra time to read on-screen text
MIN_SCENE = 1.4


@dataclass
class TimedLine:
    speaker: str
    text: str
    start: float  # seconds from the start of its scene
    end: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SceneStory:
    """What the planner needs to draw one screenplay scene."""

    direction: str
    on_screen: str
    lines: list[TimedLine] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"direction": self.direction, "on_screen": self.on_screen, "lines": [ln.to_dict() for ln in self.lines]}


@dataclass
class Voiced:
    voice_path: Path
    tts_words: list[Word]
    words: list[CaptionWord]
    scenes: list[Scene]
    stories: list[SceneStory]
    voices: dict[str, VoiceChoice]
    audio_seconds: float
    pauses_removed: float


_CAPS = re.compile(r"\b[A-Z]{2,}\b")


def speakable(text: str) -> str:
    """Shouted words in capitals ("BRO!") would be spelled out letter by letter: say them normally."""
    return _CAPS.sub(lambda m: m.group(0).capitalize(), text)


def _caption_words(text: str, spoken: str, words: list[Word], duration: float) -> list[CaptionWord]:
    """Caption words as written, timed from the voice. When the voice read different text (Hinglish read
    from Devanagari), the times are matched word by word, or spread by length."""
    if clean_script(spoken).casefold() == clean_script(text).casefold() or not words:
        return align(text, words, duration)
    tokens = _tokens(clean_script(text))
    if len(tokens) == len(words):
        return [CaptionWord(d, w.start, w.end, b, s) for (d, b, s), w in zip(tokens, words)]
    start, end = words[0].start, words[-1].end
    weights = [max(1, len(d)) for d, _, _ in tokens]
    total, t, out = sum(weights), start, []
    for (d, b, s), wt in zip(tokens, weights):
        step = (end - start) * wt / total
        out.append(CaptionWord(d, t, t + step, b, s))
        t += step
    return out


def _write_wav(path: Path, audio: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def voice_screenplay(sp: Screenplay, folder: Path, narrator_voice: str, voice_speed: int,
                     max_pause: float = 0.35, tail: float = 0.6) -> Voiced:
    voices = assign_voices(sp, narrator_voice)
    line_dir = folder / "lines"
    line_dir.mkdir(parents=True, exist_ok=True)
    jobs = [(i, j, ln) for i, s in enumerate(sp.scenes) for j, ln in enumerate(s.lines)]

    def speak(job):
        i, j, ln = job
        vc = voices.get(ln.speaker, voices["narrator"])
        mp3, wav = line_dir / f"{i:02d}-{j:02d}.mp3", line_dir / f"{i:02d}-{j:02d}.wav"
        spoken = speakable(ln.speak or ln.text)
        words = synthesize(spoken, mp3, vc.voice, rate=f"{voice_speed + vc.rate:+d}%", pitch=f"{vc.pitch:+d}Hz")
        words, removed = tighten_pauses(mp3, words, wav, max_pause=max_pause, lead=0.03, tail=0.08)
        audio = decode_mono(wav)
        wav.unlink(missing_ok=True)
        return spoken, words, audio, removed

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(zip([(i, j) for i, j, _ in jobs], pool.map(speak, jobs)))

    pieces: list[np.ndarray] = []
    t = 0.0
    tts_words: list[Word] = []
    words: list[CaptionWord] = []
    scenes: list[Scene] = []
    stories: list[SceneStory] = []
    removed_total = 0.0

    def pad(seconds: float) -> None:
        nonlocal t
        n = int(round(seconds * SR))
        if n > 0:
            pieces.append(np.zeros(n, dtype=np.float32))
            t += n / SR

    for i, s in enumerate(sp.scenes):
        start = t
        story = SceneStory(s.direction, s.on_screen)
        previous = None
        for j, ln in enumerate(s.lines):
            spoken, line_words, audio, removed = results[(i, j)]
            removed_total += removed
            if previous is not None:
                pad(GAP_SAME_SPEAKER if previous == ln.speaker else GAP_NEW_SPEAKER)
            length = len(audio) / SR
            captions = _caption_words(ln.text, spoken, line_words, length)
            if captions:  # captions never run across two lines
                captions[-1].break_after = captions[-1].sentence_end = True
            words += [replace(w, start=w.start + t, end=w.end + t) for w in captions]
            tts_words += [replace(w, start=w.start + t, end=w.end + t) for w in line_words]
            story.lines.append(TimedLine(ln.speaker, ln.text, round(t - start, 3), round(t - start + length, 3)))
            pieces.append(audio.astype(np.float32))
            t += length
            previous = ln.speaker
        hold = SCENE_TAIL if s.lines else SILENT_SCENE
        if s.on_screen:
            hold += ON_SCREEN_HOLD
        pad(max(hold, MIN_SCENE - (t - start)))
        text = " ".join(ln.text for ln in s.lines) or s.on_screen or s.direction
        scenes.append(Scene(i, round(start, 3), round(t, 3), text))
        stories.append(story)

    audio_seconds = t
    voice_path = folder / "voice.wav"
    _write_wav(voice_path, np.concatenate(pieces) if pieces else np.zeros(SR, dtype=np.float32))
    if scenes:  # the last scene runs to the end of the narrated part
        scenes[-1].end = round(audio_seconds + tail, 3)
    return Voiced(voice_path, tts_words, words, scenes, stories, voices, audio_seconds, removed_total)
