import subprocess
import wave

import numpy as np
import pytest

from app.audio.mixer import decode_mono
from app.audio.synth import SR
from app.media import ffmpeg_exe, media_duration
from app.pipeline.pauses import tighten_pauses
from app.pipeline.tts import Word


@pytest.fixture
def speech(tmp_path):
    """Three 'words' of tone with silences of 0.2 s, 1.2 s and 0.9 s around them, like Edge TTS output."""
    path = tmp_path / "v.wav"
    tone = lambda s: 0.5 * np.sin(2 * np.pi * 220 * np.arange(int(s * SR)) / SR)  # noqa: E731
    silence = lambda s: np.zeros(int(s * SR))  # noqa: E731
    audio = np.concatenate([silence(0.5), tone(0.6), silence(0.2), tone(0.5), silence(1.2), tone(0.7), silence(0.9)])
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((audio * 32767).astype("<i2").tobytes())
    words = [Word("a", 0.5, 1.1), Word("b", 1.3, 1.8), Word("c", 3.0, 3.7)]
    return path, words


def test_long_pauses_shortened_short_ones_kept_and_timings_shifted(speech, tmp_path):
    path, words = speech
    new, removed = tighten_pauses(path, words, tmp_path / "t.wav", max_pause=0.35, lead=0.08, tail=0.25)
    gaps = [new[i + 1].start - new[i].end for i in range(len(new) - 1)]
    assert gaps[0] == pytest.approx(0.2, abs=0.01)  # short pause untouched
    assert gaps[1] == pytest.approx(0.35, abs=0.03)  # 1.2 s pause shortened
    assert new[0].start == pytest.approx(0.08, abs=0.02)  # leading silence trimmed
    out = media_duration(tmp_path / "t.wav")
    assert out == pytest.approx(new[-1].end + 0.25, abs=0.03)  # trailing silence trimmed
    # lead 0.5→0.08 (0.42 s) + long pause 1.2→0.35 (0.85 s) + tail 0.9→0.25 (0.65 s)
    assert removed == pytest.approx(1.92, abs=0.06)


def test_tightening_removes_only_silence(speech, tmp_path):
    path, words = speech
    tighten_pauses(path, words, tmp_path / "t.wav")
    a, b = decode_mono(path), decode_mono(tmp_path / "t.wav")
    kept = float(np.sum(b.astype(np.float64) ** 2) / np.sum(a.astype(np.float64) ** 2))
    assert kept > 0.995


def test_word_inside_a_noisy_gap_is_never_cut(tmp_path):
    """If the 'pause' isn't actually silent (e.g. a breath or a word the timings missed), keep it."""
    path = tmp_path / "n.wav"
    audio = 0.4 * np.sin(2 * np.pi * 300 * np.arange(3 * SR) / SR)  # sound the whole time
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((audio * 32767).astype("<i2").tobytes())
    new, removed = tighten_pauses(path, [Word("a", 0.0, 0.8), Word("b", 2.2, 3.0)], tmp_path / "t.wav")
    assert removed == 0.0 and new[1].start == 2.2


def test_voice_speed_reaches_the_tts_rate(monkeypatch, tmp_path):
    from app.pipeline import short

    seen = {}

    def fake_synth(text, out, voice, rate="+0%"):
        seen["rate"] = rate
        raise RuntimeError("stop here")

    monkeypatch.setattr(short, "synthesize", fake_synth)
    with pytest.raises(RuntimeError, match="stop here"):
        short.make_short("नमस्ते", out_dir=tmp_path, voice_speed=25)
    assert seen["rate"] == "+25%"
    with pytest.raises(ValueError):
        short.make_short("नमस्ते", out_dir=tmp_path, voice_speed=500)
