import subprocess
import wave

import numpy as np
import pytest
from PIL import Image

from app.audio import sfx
from app.audio.mixer import MixLevels, SfxEvent, _speech_gate, mix
from app.audio.synth import SR, MusicSpec, make_music
from app.media import ffmpeg_exe
from app.render.background import MotionBackdrop
from app.render.branding import IntroSting, OutroCTA, ProgressBar, Watermark, wordmark


def rms(a):
    return float(np.sqrt(np.mean(np.square(a))))


# ---------- music ----------

def test_music_is_stereo_normalised_and_the_right_length():
    m = make_music(12.0, seed=5)
    assert m.shape == (12 * SR, 2) and m.dtype == np.float32
    assert 0.99 <= np.max(np.abs(m)) <= 1.0
    assert rms(m[SR:5 * SR]) > 0.05  # not silent
    assert abs(np.corrcoef(m[:, 0], m[:, 1])[0, 1]) < 0.95  # real stereo width


def test_music_differs_per_seed_but_is_reproducible():
    assert MusicSpec.from_seed(1) == MusicSpec.from_seed(1)
    a, b = make_music(4.0, 1), make_music(4.0, 2)
    assert np.array_equal(a, make_music(4.0, 1)) and not np.array_equal(a, b)


def test_music_is_dark_not_hissy():
    m = make_music(10.0, 3).mean(axis=1)
    p = np.abs(np.fft.rfft(m)) ** 2
    f = np.fft.rfftfreq(len(m), 1 / SR)
    assert p[f > 4000].sum() / p.sum() < 0.05


# ---------- sound effects ----------

@pytest.mark.parametrize("kind", sfx.KINDS)
def test_sound_effects_are_short_and_normalised(kind):
    s = sfx.sound(kind)
    assert 0.05 < len(s) / SR < 2.0
    assert 0.5 < np.max(np.abs(s)) <= 1.0


def test_riser_lead_in_ends_on_the_moment():
    assert sfx.lead_in("riser") == pytest.approx(len(sfx.riser()) / SR, abs=0.01)


# ---------- mixer ----------

@pytest.fixture
def voice(tmp_path):
    """1 s tone, 1 s silence, 1 s tone: like speech with a pause."""
    out = tmp_path / "v.wav"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=220:duration=3,volume='if(between(t,1,2),0,0.5)':eval=frame", str(out)], check=True)
    return out


def test_speech_gate_follows_the_voice():
    v = np.concatenate([np.full(SR, 0.3) * np.sin(np.arange(SR)), np.zeros(SR), np.full(SR, 0.3) * np.sin(np.arange(SR))])
    g = _speech_gate(v, 3 * SR, 0)
    assert g[int(0.5 * SR)] > 0.9 and g[int(1.9 * SR)] < 0.2 and g[int(2.5 * SR)] > 0.9


def test_mix_ducks_music_under_voice_and_writes_stereo_wav(voice, tmp_path):
    music = np.tile(np.sin(2 * np.pi * 110 * np.arange(4 * SR) / SR)[:, None], (1, 2)).astype(np.float32)
    out = mix(tmp_path / "m.wav", 4.0, voice, voice_offset=0.5, music=music,
              events=[SfxEvent(3.6, "pop")], levels=MixLevels(music_db=-20, music_gap_boost_db=8))
    with wave.open(str(out)) as w:
        assert (w.getnchannels(), w.getframerate(), w.getnframes()) == (2, SR, 4 * SR)
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, 2).mean(axis=1) / 32767
    lone_music = x[int(0.1 * SR):int(0.4 * SR)]  # before the voice starts: boosted music only
    under_voice = x[int(0.9 * SR):int(1.3 * SR)]
    gap = x[int(2.0 * SR):int(2.4 * SR)]  # pause in the voice
    assert rms(lone_music) > 0.01 and rms(gap) > rms(lone_music) * 0.5
    assert np.max(np.abs(x)) <= 0.99


# ---------- branding ----------

def test_wordmark_and_watermark_render():
    w = wordmark(120)
    assert w.mode == "RGBA" and 100 <= w.height <= 220 and w.width > w.height * 2
    frame = Image.new("RGB", (1080, 1920))
    Watermark((1080, 1920)).draw(frame)
    assert frame.getbbox() is not None


def test_progress_bar_grows():
    bar = ProgressBar((1080, 1920), 10.0)
    a, b = Image.new("RGB", (1080, 1920)), Image.new("RGB", (1080, 1920))
    bar.draw(a, 2.0)
    bar.draw(b, 8.0)
    filled = lambda im: sum(1 for x in range(0, 1080, 10) if im.getpixel((x, 5))[2] > 200)  # noqa: E731
    assert filled(b) > filled(a) > 0


@pytest.mark.parametrize("cls,duration", [(IntroSting, 1.0), (OutroCTA, 2.0)])
def test_intro_and_outro_animate(cls, duration):
    card = cls((1080, 1920), MotionBackdrop((1080, 1920)), duration)
    a, b = card.frame(0.02), card.frame(duration * 0.8)
    assert a.size == b.size == (1080, 1920) and a.mode == b.mode == "RGB"
    assert a.tobytes() != b.tobytes()


def test_user_logo_replaces_wordmark(tmp_path, monkeypatch):
    from app.render import branding

    logo = tmp_path / "logo.png"
    Image.new("RGBA", (300, 100), (255, 0, 0, 255)).save(logo)
    monkeypatch.setattr(branding, "LOGO_FILE", logo)
    branding.wordmark.cache_clear()
    try:
        assert branding.wordmark(50).size == (150, 50)
    finally:
        branding.wordmark.cache_clear()


# ---------- pipeline wiring ----------

def test_sound_effect_plan(tmp_path):
    from app.pipeline.scenes import Scene
    from app.pipeline.short import _sound_effects
    from app.pipeline.visuals import SceneAsset
    from app.render.graphics import GraphicSpec
    from app.render.scene_track import SceneTrack

    scenes = [Scene(0, 0, 3, "a"), Scene(1, 3, 6, "b"), Scene(2, 6, 9, "c?")]
    assets = [SceneAsset(0, "graphic", None, GraphicSpec("list", headline="x", items=["a", "b"]), "graphic"),
              SceneAsset(1, "graphic", None, GraphicSpec("headline", headline="y"), "graphic"),
              SceneAsset(2, "graphic", None, GraphicSpec("question", headline="z?"), "graphic")]
    track = SceneTrack(scenes, assets, (1080, 1920), 30)
    events = _sound_effects(scenes, assets, track, intro_len=1.0, content=9.0, outro_len=2.0)
    kinds = [(round(e.at, 2), e.kind) for e in events]
    assert (0.0, "impact") in kinds and (1.0, "whoosh") in kinds
    assert (4.0, "whoosh") in kinds  # cut to scene 1
    assert (7.0, "riser") in kinds and (7.0, "impact") in kinds  # closing question
    assert sum(k == "pop" for _, k in kinds) >= 3  # list items + headline icon + outro button
    assert kinds == sorted(kinds, key=lambda e: e[0])


def test_video_options_from_theme_with_overrides():
    from app.pipeline.short import VideoOptions

    o = VideoOptions.from_theme(music=False, intro=None)
    assert o.music is False and o.intro is True


def test_music_plays_loud_in_feature_ranges(voice, tmp_path):
    music = np.tile(np.sin(2 * np.pi * 110 * np.arange(6 * SR) / SR)[:, None], (1, 2)).astype(np.float32)
    out = mix(tmp_path / "m.wav", 6.0, voice, voice_offset=0.0, music=music, feature_ranges=[(4.0, 6.0)])
    with wave.open(str(out)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, 2).mean(axis=1) / 32767
    gap_after_voice = x[int(3.3 * SR):int(3.7 * SR)]  # voice ended, normal "pause" level
    outro = x[int(4.5 * SR):int(5.5 * SR)]
    assert rms(outro) > 2 * rms(gap_after_voice)
