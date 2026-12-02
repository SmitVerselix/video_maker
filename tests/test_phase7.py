import re

import pytest
from PIL import Image

from app.pipeline.align import CaptionWord
from app.pipeline.planner import ScenePlan, plan_scenes
from app.pipeline.posting import make_posting_kit
from app.pipeline.scenes import Scene, split_scenes
from app.pipeline.subtitles import SubtitleRenderer, group_subtitles, to_srt
from app.render.background import MotionBackdrop
from app.render.branding import OutroCTA
from app.render.graphics import GraphicSpec
from app.render.media_frames import FramedPhoto, KenBurns, photo_source
from app.render.thumbnail import make_thumbnail


def words(n=60, step=0.4, sentence_every=8):
    return [CaptionWord(f"शब्द{i}", i * step, i * step + 0.35, (i + 1) % sentence_every == 0, (i + 1) % sentence_every == 0)
            for i in range(n)]


# ---------- pacing ----------

def test_long_pacing_makes_fewer_longer_scenes():
    w = words(120)
    short, long = split_scenes(w, 48.0, "short"), split_scenes(w, 48.0, "long")
    assert len(long) < len(short)
    assert all(s.duration <= 10.5 for s in long)


# ---------- subtitles ----------

def test_subtitle_cues_fit_two_lines_and_cover_speech_in_order():
    cues = group_subtitles(words(80), 1920)
    assert all(1 <= len(c.lines) <= 2 for c in cues)
    assert all(c.end > c.start for c in cues)
    assert all(cues[i].end <= cues[i + 1].start + 1e-9 for i in range(len(cues) - 1))
    assert " ".join(" ".join(c.lines) for c in cues).split() == [f"शब्द{i}" for i in range(80)]


def test_srt_format_and_offset():
    cues = group_subtitles(words(10), 1920)
    srt = to_srt(cues, offset=1.0)
    first = srt.split("\n\n")[0].splitlines()
    assert first[0] == "1" and re.fullmatch(r"00:00:01,\d{3} --> 00:00:\d{2},\d{3}", first[1])
    assert srt.endswith("\n")


def test_subtitle_renderer_draws_at_bottom_only_during_cues():
    cues = group_subtitles(words(10), 1920)
    r = SubtitleRenderer(cues, (1920, 1080))
    blank = Image.new("RGB", (1920, 1080), (40, 20, 60))
    f = blank.copy()
    r.draw(f, cues[0].start + 0.05)
    box = Image.frombytes("RGB", f.size, bytes(a ^ b for a, b in zip(f.tobytes(), blank.tobytes()))).getbbox()
    assert box is not None and box[1] > 1080 * 0.7  # only the bottom part changed
    g = blank.copy()
    r.draw(g, cues[-1].end + 5)
    assert g.tobytes() == blank.tobytes()


# ---------- landscape layouts ----------

def test_photo_layout_depends_on_frame_shape(tmp_path):
    tall, wide = tmp_path / "t.jpg", tmp_path / "w.jpg"
    Image.new("RGB", (800, 1300), (90, 40, 120)).save(tall)
    Image.new("RGB", (1500, 1000), (90, 40, 120)).save(wide)
    assert isinstance(photo_source(tall, (1920, 1080), 3), FramedPhoto)
    assert isinstance(photo_source(wide, (1920, 1080), 3), KenBurns)
    framed = photo_source(tall, (1920, 1080), 3)
    assert framed.frame(1.0).size == (1920, 1080)
    assert framed.fg_size[1] <= 1080 and framed.x > 0  # centred card that fits the height


def test_landscape_graphic_cards_and_track(tmp_path):
    from app.pipeline.visuals import SceneAsset
    from app.render.scene_track import SceneTrack

    scenes = [Scene(0, 0, 3, "a"), Scene(1, 3, 6, "b")]
    assets = [SceneAsset(0, "graphic", None, GraphicSpec("list", headline="3 राज़", items=["एक", "दो", "तीन"]), "graphic"),
              SceneAsset(1, "graphic", None, GraphicSpec("versus", left="A", right="B"), "graphic")]
    track = SceneTrack(scenes, assets, (1920, 1080), 30)
    a, b = track.frame(2.5), track.frame(5.0)
    assert a.size == b.size == (1920, 1080) and a.tobytes() != b.tobytes()
    assert track.graphic_events()  # list pops still reported in landscape
    track.close()


def test_outro_and_thumbnail_in_landscape(tmp_path):
    f = OutroCTA((1920, 1080), MotionBackdrop((1920, 1080)), 2.0).frame(1.5)
    assert f.size == (1920, 1080)
    png, jpg = make_thumbnail(tmp_path, "MrBeast ki poori", "kahani", None, size=(1280, 720))
    with Image.open(jpg) as im:
        assert im.size == (1280, 720)


# ---------- chapters + posting ----------

def test_chapter_segments():
    from app.pipeline.short import chapter_segments

    scenes = [Scene(i, i * 8.0, (i + 1) * 8.0, f"scene {i}") for i in range(40)]  # 320 s
    plans = [ScenePlan(i, "graphic", "q", "p", GraphicSpec(headline=f"Head {i}")) for i in range(40)]
    segs = chapter_segments(scenes, plans, intro_len=1.0)
    assert 3 <= len(segs) <= 11
    assert segs[0][0] == 0.0 and segs[0][2] == "Head 0"
    assert all(segs[i + 1][0] - segs[i][0] >= 10 for i in range(len(segs) - 1))
    assert chapter_segments(scenes[:3], plans[:3], 1.0) == []  # too short for chapters


SCRIPT = "MrBeast की कहानी। फिर 2012 में शुरुआत हुई। आज वो global brand हैं। सवाल ये है, record कौन तोड़ेगा?"


def test_long_posting_kit_has_chapters_no_shorts_tag_and_srt_checklist():
    segs = [(0.0, "intro", "Shuruaat"), (40.0, "middle", "Safar"), (90.0, "end", "Aaj")]
    kit = make_posting_kit(SCRIPT, "hinglish", None, video_format="long", chapter_segments=segs, duration=16 * 60)
    assert "#Shorts" not in kit.hashtags and kit.hashtags[0] == "#VOIDRUSH"
    assert "0:00 Shuruaat\n0:40 Safar\n1:30 Aaj" in kit.description
    joined = " ".join(kit.checklist)
    assert "captions.srt" in joined and "1280×720" in joined and "verified" in joined


def test_gemini_chapter_titles_used_when_valid():
    class FakeGemini:
        def generate_json(self, prompt, schema, **kw):
            assert "Chapter segments" in prompt and "long-form" in kw["system"]
            return {"titles": ["MrBeast ka safar"], "description": "d", "hashtags": ["#Shorts", "mrbeast"], "tags": ["a"],
                    "pinned_comment": "c", "instagram_caption": "i", "instagram_hashtags": [], "thumbnail_top": "MrBeast",
                    "thumbnail_highlight": "safar", "chapter_titles": ["Shuruaat", "999 videos", "Aaj"]}

    segs = [(0.0, "a", "F1"), (40.0, "b", "F2"), (90.0, "c", "F3")]
    kit = make_posting_kit(SCRIPT, "hinglish", FakeGemini(), video_format="long", chapter_segments=segs)
    assert [c["title"] for c in kit.chapters] == ["Shuruaat", "F2", "Aaj"]  # made-up number → fallback title
    assert "#Shorts" not in kit.hashtags


# ---------- batching ----------

def test_gemini_planning_is_batched_for_long_videos():
    calls = []

    class FakeGemini:
        def generate_json(self, prompt, schema, **kw):
            ids = [int(m) for m in re.findall(r"(?m)^(\d+) \| ", prompt)]
            calls.append(ids)
            return {"scenes": [{"id": i, "visual": "photo", "search_query": "laptop", "image_prompt": "p",
                                "upload_index": -1, "graphic": {"template": "headline", "headline": "h"}} for i in ids]}

    scenes = [Scene(i, i * 6.0, (i + 1) * 6.0, f"वाक्य {i}") for i in range(60)]
    plans = plan_scenes(scenes, "script", [], FakeGemini())
    assert len(calls) == 3 and sorted(i for c in calls for i in c) == list(range(60))
    assert all(p.source == "gemini" for p in plans)


def test_transliteration_is_batched(monkeypatch):
    from app.pipeline import transliterate

    sizes = []

    class FakeGemini:
        def generate_json(self, prompt, schema, **kw):
            hindi = prompt.split("Words:\n", 1)[1].splitlines()
            sizes.append(len(hindi))
            return {"words": [{"hindi": h, "roman": "x"} for h in hindi]}

    monkeypatch.setattr(transliterate, "MAP_BATCH", 50)
    words_ = [f"शब्द{i}" for i in range(120)]
    assert transliterate.to_roman(words_, FakeGemini()) == ["x"] * 120
    assert sizes == [50, 50, 20]


def test_library_migrates_old_databases(tmp_path, monkeypatch):
    import sqlite3

    from app import config, library

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    conn = sqlite3.connect(tmp_path / "library.db")  # a Phase 6 database without the format column
    conn.execute("CREATE TABLE videos (id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL, stage TEXT NOT NULL DEFAULT '', "
                 "progress REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '', "
                 "duration REAL NOT NULL DEFAULT 0, posted INTEGER NOT NULL DEFAULT 0, posted_at TEXT NOT NULL DEFAULT '')")
    conn.execute("INSERT INTO videos (id, created, status) VALUES ('old1', '2026-12-01T10:00:00', 'done')")
    conn.commit()
    conn.close()
    assert library.get("old1").format == "short"
    library.create("new1", video_format="long")
    assert library.get("new1").format == "long"


def test_number_words_count_as_script_numbers():
    from app.pipeline.planner import invented_numbers
    from app.pipeline.posting import clean_title

    script = "आज हम बात करेंगे internet के छह सबसे दिलचस्प creators की"
    assert clean_title("Internet ke 6 sabse dilchasp creators", script) is not None
    assert invented_numbers(GraphicSpec("stat", number="6", label="creators"), script) == set()
    assert clean_title("Internet ke 7 creators", script) is None


def test_repeated_templates_are_varied():
    from app.pipeline.planner import _vary_templates

    plans = [ScenePlan(i, "graphic" if i % 2 == 0 else "photo", "q", "p",
                       GraphicSpec("kinetic", headline="हर video पहले से बड़ा और बेहतर")) for i in range(8)]
    _vary_templates(plans)
    templates = [p.graphic.template for p in plans if p.visual == "graphic"]
    assert templates == ["kinetic", "headline", "kinetic", "headline"]
    assert len(plans[2].graphic.headline.split()) <= 4


def test_thumbnail_pill_never_gets_a_filler_word():
    class FakeGemini:
        def generate_json(self, *a, **k):
            return {"titles": ["x"], "description": "d", "hashtags": [], "tags": [], "pinned_comment": "c",
                    "instagram_caption": "i", "instagram_hashtags": [], "thumbnail_top": "INTERNET KE",
                    "thumbnail_highlight": ""}

    kit = make_posting_kit(SCRIPT, "hinglish", FakeGemini())
    assert (kit.thumbnail_top, kit.thumbnail_highlight) == ("INTERNET KE", "")


def test_hinglish_kit_never_contains_devanagari():
    class FakeGemini:
        def generate_json(self, *a, **k):
            return {"titles": ["इन creators ने कैसे बदली internet की दुनिया? 🤯"], "description": "MrBeast की कहानी",
                    "hashtags": [], "tags": [], "pinned_comment": "आपका favourite कौन है?", "instagram_caption": "देखो",
                    "instagram_hashtags": [], "thumbnail_top": "MrBeast", "thumbnail_highlight": "कैसे बना?"}

    kit = make_posting_kit(SCRIPT, "hinglish", FakeGemini())
    text = " ".join([*kit.titles, kit.description, kit.pinned_comment, kit.instagram_caption,
                     kit.thumbnail_top, kit.thumbnail_highlight])
    assert not re.search(r"[ऀ-ॿ]", text)
    assert kit.titles[0].startswith("in creators ne kaise") and kit.titles[0].endswith("🤯")
    hindi = make_posting_kit(SCRIPT, "hindi", FakeGemini())
    assert re.search(r"[ऀ-ॿ]", hindi.titles[0])  # Hindi mode keeps Devanagari
