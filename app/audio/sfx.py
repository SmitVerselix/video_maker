"""Sound effects synthesized in code: whoosh, impact, pop, riser, ring. Original, so no licensing issues."""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from app.audio.synth import SR, _decay, _t

KINDS = ("whoosh", "impact", "pop", "riser", "ring")


def _lowpass_sweep(x: np.ndarray, cutoff_hz: np.ndarray) -> np.ndarray:
    """One-pole low-pass whose cutoff changes per sample (short sounds only; plain Python loop)."""
    a = 1 - np.exp(-2 * np.pi * np.clip(cutoff_hz, 20, SR / 2.2) / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc += a[i] * (x[i] - acc)
        y[i] = acc
    return y


def _norm(x: np.ndarray, peak: float = 1.0) -> np.ndarray:
    m = np.max(np.abs(x)) or 1.0
    return x * (peak / m)


@lru_cache(maxsize=16)
def whoosh(variant: int = 0) -> np.ndarray:
    """Air rushing past: noise with a cutoff that sweeps up and back, panned across (stereo)."""
    dur = 0.55
    n = int(dur * SR)
    noise = np.random.default_rng(10 + variant).standard_normal(n)
    p = np.linspace(0, 1, n)
    peak_at = 0.55 + 0.1 * variant
    shape = np.where(p < peak_at, p / peak_at, (1 - p) / (1 - peak_at))
    body = _lowpass_sweep(noise, 300 + 5200 * shape**1.5)
    body = _norm(body * shape**1.2)
    pan = p if variant % 2 == 0 else 1 - p
    return np.stack([body * np.sqrt(1 - pan), body * np.sqrt(pan)], axis=1).astype(np.float32)


@lru_cache(maxsize=1)
def impact() -> np.ndarray:
    """Deep cinematic hit: falling sub tone + noise burst."""
    t = _t(1.3)
    freq = 34 + 60 * np.exp(-t / 0.09)
    sub = np.sin(2 * np.pi * np.cumsum(freq) / SR) * _decay(len(t), 0.45)
    burst = np.random.default_rng(20).standard_normal(len(t)) * _decay(len(t), 0.05)
    burst = _lowpass_sweep(burst, np.full(len(t), 2500.0))
    hit = np.tanh(1.8 * (sub + 0.8 * _norm(burst)))
    return _norm(hit).astype(np.float32)


@lru_cache(maxsize=1)
def pop() -> np.ndarray:
    """Short bright blip for items appearing on screen."""
    t = _t(0.09)
    freq = 700 + 900 * (t / t[-1])
    tone = np.sin(2 * np.pi * np.cumsum(freq) / SR) * _decay(len(t), 0.025)
    return _norm(tone, 0.8).astype(np.float32)


@lru_cache(maxsize=1)
def riser() -> np.ndarray:
    """Tension build-up into a reveal: noise opening up + rising tone, then a clean cut."""
    dur = 1.4
    n = int(dur * SR)
    p = np.linspace(0, 1, n)
    noise = _lowpass_sweep(np.random.default_rng(30).standard_normal(n), 200 + 7000 * p**2)
    tone = np.sin(2 * np.pi * np.cumsum(180 + 700 * p**2) / SR)
    x = (_norm(noise) * 0.7 + tone * 0.35) * p**2
    x[-int(0.02 * SR):] *= np.linspace(1, 0, int(0.02 * SR))
    return _norm(x).astype(np.float32)


@lru_cache(maxsize=1)
def ring() -> np.ndarray:
    """An old alarm-clock bell: a hammer striking a metal bell about 18 times a second."""
    t = _t(0.6)
    strikes = (t * 18) % 1.0  # time since the last strike, in strike periods
    env = np.exp(-strikes * 6) * np.minimum(1, (0.6 - t) / 0.05)
    bell = np.sin(2 * np.pi * 2350 * t) + 0.6 * np.sin(2 * np.pi * 3720 * t) + 0.3 * np.sin(2 * np.pi * 5400 * t)
    return _norm(bell * env, 0.7).astype(np.float32)


def sound(kind: str, variant: int = 0) -> np.ndarray:
    if kind == "whoosh":
        return whoosh(variant % 3)
    return {"impact": impact, "pop": pop, "riser": riser, "ring": ring}[kind]()


def lead_in(kind: str) -> float:
    """How long before the moment the sound should start (a riser ends exactly on the moment)."""
    return {"whoosh": 0.3, "riser": 1.4, "impact": 0.0, "pop": 0.0, "ring": 0.0}[kind]
