import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.media import ffmpeg_exe
from app.pipeline.align import CaptionWord
from app.pipeline.planner import ScenePlan, offline_plan, plan_scenes
from app.pipeline.scenes import Scene, split_scenes
from app.pipeline.transliterate import rule_based, to_roman
from app.pipeline.visuals import VisualResolver
from app.render.media_frames import ClipReader, KenBurns
from app.render.scene_track import SceneTrack
from app.services.http import ServiceError


def cw(text, start, end, brk=False, sent=False):
    return CaptionWord(text, start, end, brk, sent)


# ---------- transliteration ----------

@pytest.mark.parametrize("hindi,roman", [
    ("नाम", "naam"), ("कहानी", "kahani"), ("समझना", "samajhna"), ("अलग-अलग", "alag-alag"),
    ("बड़ा", "bada"), ("ज्ञान", "gyaan"), ("नहीं", "nahi"), ("बना?", "bana?"), ("MrBeast", "MrBeast"),
])
def test_rule_based_hinglish(hindi, roman):
    assert rule_based(hindi) == roman


def test_to_roman_falls_back_per_word_when_gemini_misses_words():
    class FakeGemini:
        def generate_json(self, *a, **k):
            return {"words": [{"hindi": "कहानी", "roman": "kahaani"}]}

    assert to_roman(["कहानी", "नाम", "YouTube"], FakeGemini()) == ["kahaani", "naam", "YouTube"]


def test_to_roman_survives_gemini_failure():
    class Broken:
        def generate_json(self, *a, **k):
            raise ServiceError("down")

    assert to_roman(["दुनिया"], Broken()) == ["duniya"]


# ---------- scenes ----------

def test_scenes_cut_at_sentences_and_cover_whole_video():
    words = [cw("a", 0.2, 1.0), cw("b", 1.0, 2.2, True, True), cw("c", 2.4, 3.0), cw("d", 3.0, 4.6, True, True),
             cw("e", 4.8, 5.2)]
    scenes = split_scenes(words, 6.0)
    assert scenes[0].start == 0.0 and scenes[-1].end == 6.0
    assert all(scenes[i].end == scenes[i + 1].start for i in range(len(scenes) - 1))
    assert scenes[0].text == "a b"
    assert scenes[-1].text.endswith("e")  # short tail merged into the previous scene


def test_long_sentence_is_split_at_max_length():
    words = [cw(f"w{i}", i * 0.5, i * 0.5 + 0.5) for i in range(30)]  # 15 s, no punctuation
    assert all(s.duration <= 6.5 for s in split_scenes(words, 15.5))


# ---------- planner ----------

SCENES = [Scene(0, 0, 3, "MrBeast challenges की कहानी"), Scene(1, 3, 6, "सवाल ये है?"), Scene(2, 6, 9, "उन्होंने शुरुआत की")]


def test_offline_plan_never_puts_script_words_in_ai_prompts():
    for p in offline_plan(SCENES, []):
        assert "MrBeast" not in p.image_prompt
        assert p.stock_query and p.image_prompt and p.headline
    assert offline_plan(SCENES, [])[1].visual == "graphic"  # question → graphic


def test_offline_plan_uses_every_upload(tmp_path):
    up = tmp_path / "me.png"
    Image.new("RGB", (10, 10)).save(up)
    plans = offline_plan(SCENES, [up])
    assert [p.upload for p in plans if p.visual == "upload"] == [str(up)]


def test_gemini_plan_validates_answers_and_appends_style(tmp_path):
    up = tmp_path / "clip.png"
    Image.new("RGB", (10, 10)).save(up)

    class FakeGemini:
        def generate_json(self, prompt, schema, **kw):
            assert "clip.png" in prompt and len(kw["images"]) == 1
            return {"scenes": [
                {"id": 0, "visual": "upload", "upload_index": 0, "stock_query": "q", "image_prompt": "p", "headline": "h"},
                {"id": 1, "visual": "upload", "upload_index": 0, "stock_query": "q", "image_prompt": "p", "headline": "h"},
                {"id": 2, "visual": "nonsense", "upload_index": -1, "stock_query": "", "image_prompt": "", "headline": ""},
            ]}

    plans = plan_scenes(SCENES, "script", [up], FakeGemini())
    assert plans[0].visual == "upload" and plans[0].upload == str(up)
    assert plans[1].visual == "stock_video"  # same upload can't be used twice
    assert plans[2].visual in {"stock_video", "ai_image", "graphic"} and plans[2].stock_query
    assert "no text" in plans[0].image_prompt and all(p.source == "gemini" for p in plans)


def test_planner_falls_back_offline_when_gemini_fails():
    class Broken:
        def generate_json(self, *a, **k):
            raise ServiceError("quota")

    assert all(p.source == "offline" for p in plan_scenes(SCENES, "s", [], Broken()))


# ---------- visuals ----------

class FakeAI:
    def __init__(self, path, fail=False):
        self.path, self.fail, self.calls = path, fail, 0

    def generate(self, prompt, size, seed=0):
        self.calls += 1
        if self.fail:
            raise ServiceError("ai down")
        return self.path


def _plan(visual, sid=0, upload=None):
    return ScenePlan(sid, visual, "city night", "a prompt", "Head", upload)


def test_stock_failure_falls_back_to_ai_then_graphic(tmp_path):
    img = tmp_path / "a.jpg"
    Image.new("RGB", (100, 100)).save(img)
    r = VisualResolver((1080, 1920), stock=[], ai=FakeAI(img), ai_budget=5)
    a = r.resolve(_plan("stock_video"), Scene(0, 0, 3, "x"))
    assert a.source == "pollinations" and "fallback after stock" in a.note

    r2 = VisualResolver((1080, 1920), stock=[], ai=FakeAI(img, fail=True), ai_budget=5)
    assert r2.resolve(_plan("ai_image"), Scene(0, 0, 3, "x")).kind == "graphic"


def test_ai_budget_is_enforced(tmp_path):
    img = tmp_path / "a.jpg"
    Image.new("RGB", (100, 100)).save(img)
    ai = FakeAI(img)
    r = VisualResolver((1080, 1920), stock=[], ai=ai, ai_budget=1)
    scenes = [Scene(i, i, i + 1, "x") for i in range(3)]
    assets = r.resolve_all([_plan("ai_image", i) for i in range(3)], scenes)
    assert sum(a.source == "pollinations" for a in assets) == 1
    assert ai.calls == 1


def test_missing_upload_falls_back(tmp_path):
    r = VisualResolver((1080, 1920), stock=[], ai=FakeAI(None, fail=True), ai_budget=0)
    a = r.resolve(_plan("upload", upload=str(tmp_path / "gone.mp4")), Scene(0, 0, 3, "x"))
    assert a.kind == "graphic" and "upload" in a.note


# ---------- frame sources + track ----------

@pytest.fixture
def clip(tmp_path) -> Path:
    out = tmp_path / "c.mp4"
    subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1",
                    "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


def test_clip_reader_fills_frame_and_loops(clip):
    r = ClipReader(clip, (108, 192), 10, 2.5)  # longer than the 1 s clip → loops
    frames = [r.frame(i / 10) for i in range(25)]
    r.close()
    assert all(f.size == (108, 192) for f in frames)
    assert frames[3].tobytes() != frames[0].tobytes()


def test_ken_burns_moves_and_never_crashes(tmp_path):
    img = tmp_path / "i.jpg"
    Image.effect_mandelbrot((300, 500), (-2, -1.5, 1, 1.5), 50).convert("RGB").save(img)
    for seed in range(4):
        kb = KenBurns(img, (108, 192), 3.0, seed=seed)
        a, b = kb.frame(0.0), kb.frame(3.0)
        assert a.size == (108, 192) and a.tobytes() != b.tobytes()
        kb.frame(-1.0), kb.frame(99.0)  # out-of-range times are clamped


def test_scene_track_switches_sources(clip, tmp_path):
    from app.pipeline.visuals import SceneAsset

    scenes = [Scene(0, 0, 1, "a"), Scene(1, 1, 2, "b")]
    assets = [SceneAsset(0, "video", str(clip), "A", "pexels"), SceneAsset(1, "graphic", None, "दुनिया", "graphic")]
    track = SceneTrack(scenes, assets, (1080, 1920), 10)
    f0, f1 = track.frame(0.0), track.frame(1.5)
    track.close()
    assert f0.size == f1.size == (1080, 1920) and f0.mode == f1.mode == "RGB"
    assert f0.tobytes() != f1.tobytes()


def test_offline_headline_is_a_key_word_not_the_caption():
    plans = offline_plan([Scene(0, 0, 3, "उनकी सबसे बड़ी खासियत थी"), Scene(1, 3, 6, "YouTube videos बनाना शुरू"),
                          Scene(2, 6, 9, "10 लाख subscribers")], [])
    assert [p.headline for p in plans] == ["खासियत", "YouTube videos", "10"]


def test_roman_headlines_keep_word_count():
    from app.pipeline.short import _roman_headlines

    assert _roman_headlines(["खासियत", "YouTube videos", "सवाल ये है?"], None) == ["khasiyat", "YouTube videos", "sawaal ye hai?"]
