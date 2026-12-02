"""Mix voice + music + sound effects into one WAV.

The music ducks automatically: quieter while the voice speaks, louder in pauses,
the intro and the outro. Levels are relative to the voice, and the final
loudness normalisation to YouTube's -14 LUFS happens when the video is encoded.
"""

from __future__ import annotations

import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.audio.sfx import lead_in, sound
from app.audio.synth import SR, _place
from app.media import ffmpeg_exe

ENV_RATE = 100  # voice envelope samples per second


@dataclass
class SfxEvent:
    at: float  # seconds in the final video
    kind: str  # see app.audio.sfx.KINDS
    gain_db: float = 0.0
    variant: int = 0


@dataclass
class MixLevels:
    music_db: float = -20.0  # music level under speech, relative to the voice
    music_gap_boost_db: float = 7.0  # how much the music comes up when nobody is speaking
    sfx_db: float = -7.0  # sound-effect peaks relative to the voice peak
    music_feature_db: float = -5.0  # music level in the intro/outro (no narration), relative to the voice


def decode_mono(path: Path) -> np.ndarray:
    out = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(out, dtype=np.float32).astype(np.float64)


def _speech_gate(voice: np.ndarray, n_total: int, offset: int) -> np.ndarray:
    """0..1 per output sample: 1 while the voice is speaking, smoothed (fast attack, slow release)."""
    hop = SR // ENV_RATE
    frames = len(voice) // hop
    if frames == 0:
        return np.zeros(n_total)
    rms = np.sqrt(np.mean(voice[: frames * hop].reshape(frames, hop) ** 2, axis=1))
    threshold = max(np.percentile(rms, 90) * 0.12, 1e-4)
    target = (rms > threshold).astype(np.float64)
    gate = np.empty_like(target)
    g = 0.0
    up, down = 1 - np.exp(-1 / (0.05 * ENV_RATE)), 1 - np.exp(-1 / (0.45 * ENV_RATE))
    for i, v in enumerate(target):
        g += (up if v > g else down) * (v - g)
        gate[i] = g
    times = (np.arange(frames) * hop + offset) / SR
    return np.interp(np.arange(n_total) / SR, times, gate, left=0.0, right=0.0)


def mix(
    out_path: Path,
    total_seconds: float,
    voice_path: Path,
    voice_offset: float = 0.0,
    music: np.ndarray | None = None,
    events: list[SfxEvent] | None = None,
    levels: MixLevels | None = None,
    feature_ranges: list[tuple[float, float]] | None = None,
) -> Path:
    """``feature_ranges``: (start, end) seconds where the music is the main sound (intro, outro)."""
    levels = levels or MixLevels()
    n = int(total_seconds * SR)
    track = np.zeros((n, 2))
    offset = int(voice_offset * SR)

    voice = decode_mono(voice_path)
    _place(track, voice, voice_offset)
    active = np.abs(voice) > 1e-4
    voice_rms = float(np.sqrt(np.mean(voice[active] ** 2))) if active.any() else 0.1
    voice_peak = float(np.max(np.abs(voice))) if len(voice) else 0.5

    if music is not None and len(music):
        m = np.zeros((n, 2))
        m[: min(n, len(music))] = music[:n]
        music_rms = float(np.sqrt(np.mean(m**2))) or 1.0
        base = voice_rms * 10 ** (levels.music_db / 20) / music_rms
        gate = _speech_gate(voice, n, offset)
        boost = 10 ** (levels.music_gap_boost_db / 20)
        gain = base * (boost - (boost - 1) * gate)  # full boost in gaps, base level under speech
        feature = voice_rms * 10 ** (levels.music_feature_db / 20) / music_rms
        for start, end in feature_ranges or []:
            ramp = np.clip(np.minimum(np.arange(n) / SR - start, end - np.arange(n) / SR) / 0.15 + 0.5, 0, 1)
            gain = np.maximum(gain, feature * ramp)  # 0.15 s ramps in and out
        track += m * gain[:, None]

    for ev in events or []:
        s = sound(ev.kind, ev.variant)
        g = voice_peak * 10 ** ((levels.sfx_db + ev.gain_db) / 20)
        _place(track, s, max(0.0, ev.at - lead_in(ev.kind)), g)

    peak = float(np.max(np.abs(track))) or 1.0
    if peak > 0.98:
        track *= 0.98 / peak
    pcm = (np.clip(track, -1, 1) * 32767).astype("<i2")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return out_path
