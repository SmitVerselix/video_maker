import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.media import ffmpeg_exe
from app.pipeline.align import CaptionWord
from app.pipeline.planner import ScenePlan, allowed_visuals, offline_plan, plan_scenes
from app.pipeline.scenes import Scene, split_scenes
from app.pipeline.transliterate import rule_based, to_roman
from app.pipeline.visuals import VisualResolver
from app.render.graphics import TEMPLATES, GraphicSpec, make_card
from app.render.background import MotionBackdrop
from app.render.media_frames import ClipReader, FramedPhoto, KenBurns, photo_source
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

SCENES = [Scene(0, 0, 3, "MrBeast challenges की कहानी"), Scene(1, 3, 6, "सवाल ये है?"), Scene(2, 6, 9, "उन्होंने 2012 में शुरुआत की")]


def test_offline_plan_never_puts_script_words_in_searches_or_prompts():
    for p in offline_plan(SCENES, []):
        assert "MrBeast" not in p.image_prompt and "MrBeast" not in p.search_query
        assert p.search_query and p.image_prompt and p.headline


def test_offline_plan_picks_question_and_stat_templates():
    plans = offline_plan(SCENES, [])
    assert plans[1].visual == "graphic" and plans[1].graphic.template == "question"
    assert plans[2].graphic.template == "stat" and plans[2].graphic.number.startswith("2012")


def test_offline_headline_is_a_key_word_not_the_caption():
    plans = offline_plan([Scene(0, 0, 3, "उनकी सबसे बड़ी खासियत थी"), Scene(2, 6, 9, "YouTube videos बनाना शुरू")], [])
    assert [p.graphic.headline for p in plans] == ["खासियत", "YouTube videos"]


def test_offline_plan_uses_every_upload(tmp_path):
    up = tmp_path / "me.png"
    Image.new("RGB", (10, 10)).save(up)
    plans = offline_plan(SCENES, [up])
    assert [p.upload for p in plans if p.visual == "upload"] == [str(up)]


def test_allowed_visuals_depend_on_configuration():
    assert allowed_visuals(False, False, 0) == ["photo", "graphic"]
    assert allowed_visuals(True, True, 2) == ["photo", "graphic", "upload", "stock_video", "ai_image"]


def test_gemini_plan_validates_answers(tmp_path):
    up = tmp_path / "clip.png"
    Image.new("RGB", (10, 10)).save(up)
    seen = {}

    class FakeGemini:
        def generate_json(self, prompt, schema, **kw):
            seen["schema"], seen["system"] = schema, kw["system"]
            assert "clip.png" in prompt and len(kw["images"]) == 1
            g = {"template": "stat", "headline": "h", "number": "300M+", "label": "subs", "icon": "groups"}
            return {"scenes": [
                {"id": 0, "visual": "upload", "upload_index": 0, "search_query": "q", "image_prompt": "p", "graphic": g},
                {"id": 1, "visual": "upload", "upload_index": 0, "search_query": "q", "image_prompt": "p",
                 "graphic": {"template": "list", "headline": "only one item", "items": ["a"]}},
                {"id": 2, "visual": "stock_video", "upload_index": -1, "search_query": "", "image_prompt": "",
                 "graphic": {"template": "bogus", "headline": ""}},
            ]}

    visuals = allowed_visuals(True, False, 0)
    plans = plan_scenes(SCENES, "script with 300M+ subscribers", [up], FakeGemini(), visuals)
    assert seen["schema"]["properties"]["scenes"]["items"]["properties"]["visual"]["enum"] == visuals
    assert "stock_video" not in seen["system"] and "ai_image" not in seen["system"]
    assert plans[0].visual == "upload" and plans[0].graphic.template == "stat"
    # the same upload can't be used twice; this scene is also a question, so it becomes the question card
    assert plans[1].visual == "graphic" and plans[1].graphic.template == "question" and plans[1].upload is None
    assert plans[2].visual in visuals and plans[2].search_query and plans[2].graphic.template == "headline"
    assert all(p.source == "gemini" for p in plans)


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


class FakePhoto:
    def __init__(self, path, pid):
        self.path, self.id, self.title, self.license, self.source, self.landing_url = path, pid, "t", "cc0", "stocksnap", "u"

    def download(self, client):
        return self.path


class FakePhotos:
    def __init__(self, results):
        self.results, self.queries = results, []

    def search(self, query, portrait=True):
        self.queries.append(query)
        return self.results.get(query, [])


def _plan(visual, sid=0, upload=None, query="concert crowd"):
    return ScenePlan(sid, visual, query, "a prompt", GraphicSpec("headline", headline="Head"), upload)


def _img(tmp_path, name="a.jpg", size=(1200, 800)):
    path = tmp_path / name
    Image.new("RGB", size, (120, 40, 160)).save(path)
    return path


def test_photo_search_tries_shorter_queries_then_graphic(tmp_path):
    img = _img(tmp_path)
    photos = FakePhotos({"crowd": [FakePhoto(img, "1")]})
    r = VisualResolver((1080, 1920), stock=[], ai=FakeAI(None, fail=True), ai_budget=0, photos=photos)
    a = r.resolve(_plan("photo"), Scene(0, 0, 3, "x"))
    assert a.source == "openverse" and a.kind == "image" and "searched 'crowd'" in a.note
    assert photos.queries == ["concert crowd", "crowd"]
    assert r.resolve(_plan("photo", 1, query="nothing here"), Scene(1, 0, 3, "x")).kind == "graphic"


def test_same_photo_is_not_reused(tmp_path):
    img = _img(tmp_path)
    photos = FakePhotos({"crowd": [FakePhoto(img, "1")]})
    r = VisualResolver((1080, 1920), stock=[], ai=FakeAI(None), ai_budget=0, photos=photos)
    a = r.resolve(_plan("photo", 0, query="crowd"), Scene(0, 0, 3, "x"))
    b = r.resolve(_plan("photo", 1, query="crowd"), Scene(1, 0, 3, "x"))
    assert a.source == "openverse" and b.kind == "graphic"


def test_ai_off_by_budget_falls_back_to_photo(tmp_path):
    img = _img(tmp_path)
    ai = FakeAI(img)
    r = VisualResolver((1080, 1920), stock=[], ai=ai, ai_budget=0,
                       photos=FakePhotos({"concert crowd": [FakePhoto(img, "9")]}))
    a = r.resolve(_plan("ai_image"), Scene(0, 0, 3, "x"))
    assert a.source == "openverse" and ai.calls == 0 and "AI images are off" in a.note


def test_ai_budget_is_enforced(tmp_path):
    img = _img(tmp_path)
    ai = FakeAI(img)
    r = VisualResolver((1080, 1920), stock=[], ai=ai, ai_budget=1, photos=FakePhotos({}))
    scenes = [Scene(i, i, i + 1, "x") for i in range(3)]
    assets = r.resolve_all([_plan("ai_image", i) for i in range(3)], scenes)
    assert sum(a.source == "pollinations" for a in assets) == 1 and ai.calls == 1


def test_missing_upload_falls_back(tmp_path):
    r = VisualResolver((1080, 1920), stock=[], ai=FakeAI(None, fail=True), ai_budget=0, photos=FakePhotos({}))
    a = r.resolve(_plan("upload", upload=str(tmp_path / "gone.mp4")), Scene(0, 0, 3, "x"))
    assert a.kind == "graphic" and "upload" in a.note


# ---------- frame sources, graphics + track ----------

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


def test_wide_photos_are_framed_tall_photos_fill(tmp_path):
    wide = tmp_path / "w.jpg"
    Image.effect_mandelbrot((1200, 800), (-2, -1.5, 1, 1.5), 50).convert("RGB").save(wide)
    tall = _img(tmp_path, "t.jpg", (800, 1300))
    framed = photo_source(wide, (1080, 1920), 3.0)
    assert isinstance(framed, FramedPhoto) and isinstance(photo_source(tall, (1080, 1920), 3.0), KenBurns)
    a, b = framed.frame(0.0), framed.frame(3.0)
    assert a.size == (1080, 1920) and a.mode == "RGB" and a.tobytes() != b.tobytes()


@pytest.mark.parametrize("template", TEMPLATES)
def test_every_template_renders_and_animates(template):
    spec = GraphicSpec(template, headline="क्या कोई record तोड़ पाएगा?", number="300M+", label="subscribers",
                       items=["2012: पहला video", "2017: Viral", "2024: Global"], left="MrBeast", right="PewDiePie",
                       icon="emoji_events")
    card = make_card(spec, (1080, 1920), MotionBackdrop((1080, 1920)), 4.0)
    early, late = card.frame(0.05), card.frame(3.5)
    assert early.size == late.size == (1080, 1920) and early.mode == "RGB"
    assert early.tobytes() != late.tobytes()


def test_graphic_spec_downgrades_when_fields_are_missing():
    assert GraphicSpec.from_dict({"template": "stat", "headline": "x", "number": "many"}).template == "headline"
    assert GraphicSpec.from_dict({"template": "versus", "left": "A"}).template == "headline"
    assert GraphicSpec.from_dict({"template": "list", "items": ["a", "b", " ", "c", "d", "e"]}).items == ["a", "b", "c", "d"]
    assert GraphicSpec.from_dict(None).headline == "VOIDRUSH"


def test_stat_counts_up_to_the_exact_number():
    from app.render.graphics import StatCard

    card = make_card(GraphicSpec("stat", number="1,250+", label="x"), (1080, 1920), MotionBackdrop((1080, 1920)), 3.0)
    assert isinstance(card, StatCard)
    assert card._number_text(0.0) == "0+" and card._number_text(1.0) == "1,250+"


def test_scene_track_switches_sources(clip, tmp_path):
    from app.pipeline.visuals import SceneAsset

    scenes = [Scene(0, 0, 1, "a"), Scene(1, 1, 2, "b"), Scene(2, 2, 3, "c")]
    assets = [SceneAsset(0, "video", str(clip), GraphicSpec(headline="A"), "pexels"),
              SceneAsset(1, "graphic", None, GraphicSpec("kinetic", headline="दुनिया का सबसे बड़ा"), "graphic"),
              SceneAsset(2, "image", str(_img(tmp_path)), GraphicSpec(headline="C"), "openverse")]
    track = SceneTrack(scenes, assets, (1080, 1920), 10)
    frames = [track.frame(0.0), track.frame(1.5), track.frame(2.5)]
    track.close()
    assert all(f.size == (1080, 1920) and f.mode == "RGB" for f in frames)
    assert len({f.tobytes() for f in frames}) == 3


def test_roman_headlines_keep_word_count():
    from app.pipeline.short import _roman_headlines

    assert _roman_headlines(["खासियत", "YouTube videos", "सवाल ये है?"], None) == ["khasiyat", "YouTube videos", "sawaal ye hai?"]


def test_romanize_graphics_converts_every_text_field():
    from app.pipeline.short import _romanize_graphics

    plan = ScenePlan(0, "graphic", "q", "p", GraphicSpec("versus", headline="कौन जीतेगा?", left="दुनिया",
                                                         right="MrBeast", items=["नाम"]))
    _romanize_graphics([plan], None)
    g = plan.graphic
    assert (g.headline, g.left, g.right, g.items) == ("kaun jitega?", "duniya", "MrBeast", ["naam"])


@pytest.mark.parametrize("text,number", [("10 करोड़ लोग", "10 करोड़"), ("5 लाख, बस", "5 लाख"),
                                         ("उन्होंने 2012 में", "2012"), ("300M+ subs", "300M+")])
def test_stat_number_detection(text, number):
    from app.pipeline.planner import _STAT

    assert _STAT.search(text).group(0) == number


def test_invented_numbers_are_detected():
    from app.pipeline.planner import invented_numbers

    script = "उन्होंने 2012 में शुरुआत की और 10 करोड़ लोग देखते हैं"
    assert invented_numbers(GraphicSpec("stat", number="10x", label="growth"), script) == set()  # 10 is in script
    assert invented_numbers(GraphicSpec("stat", number="300M+", label="subs"), script) == {"300"}
    assert invented_numbers(GraphicSpec("timeline", headline="j", items=["2012: start", "2019: viral"]), script) == {"2019"}
    assert invented_numbers(GraphicSpec("headline", headline="२०१२ की कहानी"), script) == set()  # Devanagari digits


def test_gemini_plan_drops_made_up_stats():
    class FakeGemini:
        def generate_json(self, *a, **k):
            return {"scenes": [{"id": s.id, "visual": "graphic", "upload_index": -1, "search_query": "q",
                                "image_prompt": "p", "graphic": {"template": "stat", "headline": "h",
                                                                 "number": "300M+", "label": "subscribers"}}
                               for s in SCENES]}

    plans = plan_scenes(SCENES, " ".join(s.text for s in SCENES), [], FakeGemini())
    for p in plans:
        assert "300" not in p.graphic.number + p.graphic.headline


def test_brand_grade_tames_bright_photos_and_keeps_size():
    from PIL import ImageStat

    from app.render.media_frames import brand_grade

    white = Image.new("RGB", (200, 300), (250, 250, 250))
    graded = brand_grade(white)
    assert graded.size == white.size
    assert ImageStat.Stat(graded.convert("L")).mean[0] < 120


def test_closing_question_always_gets_the_question_card():
    class FakeGemini:
        def generate_json(self, *a, **k):
            return {"scenes": [{"id": s.id, "visual": "photo", "upload_index": -1, "search_query": "question mark",
                                "image_prompt": "p", "graphic": {"template": "headline", "headline": "सवाल"}}
                               for s in SCENES]}

    plans = plan_scenes(SCENES, "s", [], FakeGemini())
    q = plans[1]  # "सवाल ये है?"
    assert q.visual == "graphic" and q.graphic.template == "question" and q.graphic.headline.endswith("?")
    assert plans[0].visual == "photo"
