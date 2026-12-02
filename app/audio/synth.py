"""Original background music, synthesized in code: a dark, minimal synth beat.

Every video gets its own track. Key, tempo, chord progression and arpeggio pattern
come from a seed, so nothing is ever copied and there's no copyright risk. Each
chord, bass note and drum hit is rendered once and then placed on the timeline,
so a full minute takes well under a second to make.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

import numpy as np

SR = 48_000

# Natural-minor scale degrees (semitones from the key) → chord quality
_MINOR_DEGREES = {0: "min", 3: "maj", 5: "min", 7: "min", 8: "maj", 10: "maj"}
PROGRESSIONS = [
    [0, 8, 3, 10],  # i  VI  III VII  (classic dark pop)
    [0, 5, 8, 7],  # i  iv  VI  v
    [0, 8, 5, 7],  # i  VI  iv  v
    [0, 10, 8, 10],  # i  VII VI  VII
    [0, 3, 10, 5],  # i  III VII iv
]
ARP_PATTERNS = [[0, 1, 2, 1, 3, 2, 1, 2], [0, 2, 1, 3, 0, 2, 1, 3], [3, 2, 1, 0, 1, 2, 3, 2]]


@dataclass(frozen=True)
class MusicSpec:
    bpm: int
    key: int  # MIDI note of the key's root (bass octave)
    progression: tuple[int, ...]
    arp: tuple[int, ...]

    @classmethod
    def from_seed(cls, seed: int) -> MusicSpec:
        rng = random.Random(seed)
        return cls(bpm=rng.choice([88, 92, 95, 98, 100, 104]), key=rng.choice(range(43, 51)),
                   progression=tuple(rng.choice(PROGRESSIONS)), arp=tuple(rng.choice(ARP_PATTERNS)))


def midi_hz(n: float) -> float:
    return 440.0 * 2 ** ((n - 69) / 12)


def _t(seconds: float) -> np.ndarray:
    return np.arange(int(seconds * SR)) / SR


def _tone(freq: float, seconds: float, harmonics: int = 4, rolloff: float = 1.5, phase: float = 0.0) -> np.ndarray:
    """Band-limited, warm tone: a few sine harmonics with falling amplitude (no aliasing, no filter needed)."""
    t = _t(seconds)
    out = np.zeros_like(t)
    for k in range(1, harmonics + 1):
        if freq * k > SR / 2.5:
            break
        out += np.sin(2 * np.pi * freq * k * t + phase * k) / k**rolloff
    return out


def _env(n: int, attack: float, release: float) -> np.ndarray:
    """Linear attack, flat, linear release (in seconds) for n samples."""
    env = np.ones(n)
    a, r = min(int(attack * SR), n), min(int(release * SR), n)
    if a:
        env[:a] = np.linspace(0, 1, a)
    if r:
        env[n - r:] *= np.linspace(1, 0, r)
    return env


def _decay(n: int, seconds: float) -> np.ndarray:
    return np.exp(-np.arange(n) / (seconds * SR))


def _place(track: np.ndarray, sound: np.ndarray, at: float, gain: float = 1.0) -> None:
    """Add ``sound`` (mono or stereo) into ``track`` (stereo) starting at ``at`` seconds."""
    start = int(at * SR)
    if start >= len(track) or start + len(sound) <= 0:
        return
    s0 = max(0, -start)
    end = min(len(track), start + len(sound))
    seg = sound[s0: s0 + end - max(start, 0)] * gain
    if seg.ndim == 1:
        seg = seg[:, None]
    track[max(start, 0): end] += seg


# ---------- instruments (rendered once each) ----------

def _pad(root: int, quality: str, seconds: float) -> np.ndarray:
    third = 3 if quality == "min" else 4
    notes = [root + 12, root + 12 + third, root + 19, root + 24]
    n = int(seconds * SR)
    left, right = np.zeros(n), np.zeros(n)
    for note in notes:
        f = midi_hz(note)
        left += _tone(f * 2 ** (-6 / 1200), seconds)[:n]  # slight detune between channels = width
        right += _tone(f * 2 ** (6 / 1200), seconds, phase=0.7)[:n]
    env = _env(n, attack=seconds * 0.3, release=seconds * 0.35)
    return np.stack([left * env, right * env], axis=1) / len(notes)


def _bass(root: int, seconds: float) -> np.ndarray:
    f = midi_hz(root)
    tone = _tone(f, seconds, harmonics=3, rolloff=1.2)
    tone = np.tanh(tone * 1.6)  # gentle saturation: audible on phone speakers
    return tone * _decay(len(tone), 0.22) * _env(len(tone), 0.004, 0.03)


def _kick() -> np.ndarray:
    t = _t(0.45)
    freq = 45 + 85 * np.exp(-t / 0.035)  # pitch drop 130 → 45 Hz
    phase = 2 * np.pi * np.cumsum(freq) / SR
    body = np.sin(phase) * _decay(len(t), 0.16)
    click = np.random.default_rng(1).standard_normal(len(t)) * _decay(len(t), 0.002) * 0.3
    return np.tanh((body + click) * 1.5)


def _noise_hit(seconds: float, decay: float, seed: int, bright: bool) -> np.ndarray:
    noise = np.random.default_rng(seed).standard_normal(int(seconds * SR))
    if bright:
        noise = np.diff(noise, prepend=0.0)  # emphasise highs (hi-hat)
    return noise * _decay(len(noise), decay) / (3.0 if bright else 2.0)


def _snare() -> np.ndarray:
    t = _t(0.3)
    tone = np.sin(2 * np.pi * 185 * t) * _decay(len(t), 0.05)
    return 0.6 * tone + _noise_hit(0.3, 0.07, 2, bright=False)


def _pluck(note: int) -> np.ndarray:
    return _tone(midi_hz(note), 0.5, harmonics=5, rolloff=1.1) * _decay(int(0.5 * SR), 0.14)


# ---------- song ----------

def make_music(duration: float, seed: int) -> np.ndarray:
    """A stereo track (n × 2, float) of ``duration`` seconds, peak-normalised to 1."""
    spec = MusicSpec.from_seed(seed)
    beat = 60.0 / spec.bpm
    bar = 4 * beat
    n_bars = math.ceil(duration / bar) + 1
    track = np.zeros((int(duration * SR) + SR, 2), dtype=np.float32)  # float32: 10 min ≈ 230 MB

    chords = [(spec.key + d, _MINOR_DEGREES[d]) for d in spec.progression]
    pads = {c: _pad(c[0], c[1], bar * 1.3) for c in set(chords)}
    basses = {c[0]: _bass(c[0], beat * 1.2) for c in chords}
    kick, snare = _kick(), _snare()
    hat = _noise_hit(0.12, 0.018, 3, bright=True)
    plucks = {}

    for b in range(n_bars):
        t0 = b * bar
        root, quality = chords[b % len(chords)]
        _place(track, pads[(root, quality)], t0, 0.55)
        drums_on = 1 <= b < n_bars - 1 and (b % 8 != 7)  # sparse first bar, a breath every 8 bars
        for step, hit in enumerate([1, 0, 0, 1, 0, 0, 1, 0]):  # bass rhythm in 8ths
            if hit and b >= 1:
                _place(track, basses[root], t0 + step * beat / 2, 0.5)
        if drums_on:
            for k in (0, 2):
                _place(track, kick, t0 + k * beat, 0.9)
            if b % 2:
                _place(track, kick, t0 + 2.5 * beat, 0.6)
            for k in (1, 3):
                _place(track, snare, t0 + k * beat, 0.35)
            for k in range(8):
                _place(track, hat, t0 + k * beat / 2, 0.22 if k % 2 else 0.1)
        if b >= 4:  # arpeggio joins after the intro
            third = 3 if quality == "min" else 4
            tones = [root + 24, root + 24 + third, root + 31, root + 36]
            for step, idx in enumerate(spec.arp):
                note = tones[idx]
                if note not in plucks:
                    plucks[note] = _pluck(note)
                at = t0 + step * beat / 2
                _place(track, plucks[note], at, 0.16)
                echo = plucks[note][:, None] * np.array([[0.0, 1.0]])  # dotted-8th echo on the right
                _place(track, echo, at + 0.75 * beat, 0.07)

    track = track[: int(duration * SR)]
    fade = min(len(track), int(0.6 * SR))  # short: the outro card should keep its energy
    track[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)[:, None]
    peak = max((float(np.max(np.abs(track[a:a + 10 * SR]))) for a in range(0, len(track), 10 * SR)), default=0.0) or 1.0
    track *= np.float32(1.0 / peak)
    return track
