import pytest
from PIL import Image

from app.pipeline.posting import (
    LANGUAGES, TAGS_MAX_CHARS, clean_hashtags, clean_tags, clean_title, make_posting_kit, to_markdown,
)
from app.render.thumbnail import make_thumbnail
from app.services.http import ServiceError

SCRIPT = ("Jimmy Donaldson, जिन्हें दुनिया MrBeast के नाम से जानती है। उन्होंने 2012 में videos बनाना शुरू किया। "
          "सवाल ये है, क्या कोई दूसरा creator उनका record तोड़ पाएगा?")


# ---------- rules ----------

def test_title_keeps_one_emoji_drops_hashtags_and_fits_100_chars():
    t = clean_title("MrBeast ka safar 🤯🔥 #shorts " + "kahani " * 30, SCRIPT)
    assert t.count("🤯") == 1 and "🔥" not in t and "#" not in t and len(t) <= 100


def test_title_with_made_up_number_is_rejected():
    assert clean_title("MrBeast ke 300 million subscribers", SCRIPT) is None
    assert clean_title("2012 mein shuru hua safar", SCRIPT) == "2012 mein shuru hua safar"


def test_all_caps_title_is_softened():
    assert clean_title("THIS IS THE CRAZIEST STORY EVER", SCRIPT) == "This is the craziest story ever"


def test_hashtags_required_first_unique_no_spaces_and_limited():
    tags = clean_hashtags(["mr beast", "#MrBeast", "#Shorts", "123", "#youtube"], ["#Shorts", "#VOIDRUSH"], 4)
    assert tags == ["#Shorts", "#VOIDRUSH", "#mrbeast", "#youtube"]


def test_tags_fit_youtube_field_counting_quotes_and_commas():
    tags = clean_tags([f"long keyword number {i}" for i in range(80)] + ["MrBeast", "mrbeast", "#viral"])
    used = sum(len(t) + (2 if " " in t else 0) for t in tags) + len(tags) - 1
    assert used <= TAGS_MAX_CHARS
    assert len({t.casefold() for t in tags}) == len(tags)
    assert all("#" not in t for t in tags)


# ---------- kit ----------

class FakeGemini:
    def __init__(self, data):
        self.data = data

    def generate_json(self, prompt, schema, **kw):
        assert "NEVER invent" in kw["system"]
        return self.data


def test_kit_from_gemini_is_validated():
    g = FakeGemini({
        "titles": ["MrBeast ke 500M subscribers", "Kya koi record tod payega? 🤯🤯", ""],
        "description": "Ek kahani.\n#tag1 #tag2",
        "hashtags": ["mrbeast", "youtube"], "tags": ["mrbeast story", "voidrush"],
        "pinned_comment": "Aapka favourite video? 👇", "instagram_caption": "Follow karo!",
        "instagram_hashtags": ["reels", "mrbeast"], "thumbnail_top": "MrBeast Kaise Bana", "thumbnail_highlight": "",
    })
    kit = make_posting_kit(SCRIPT, "hinglish", g)
    assert kit.source == "gemini" and len(kit.titles) == 3
    assert not any("500" in t for t in kit.titles)  # invented number removed
    assert kit.titles[0] == "Kya koi record tod payega? 🤯"
    assert kit.hashtags[:2] == ["#Shorts", "#VOIDRUSH"]
    assert kit.description.rstrip().endswith(" ".join(kit.hashtags))
    assert "#tag1" not in kit.description  # Gemini's hashtag line replaced by ours
    assert (kit.thumbnail_top, kit.thumbnail_highlight) == ("MrBeast Kaise", "Bana")
    assert kit.instagram_caption.endswith("#mrbeast")


def test_kit_falls_back_offline_when_gemini_fails():
    class Broken:
        def generate_json(self, *a, **k):
            raise ServiceError("down")

    kit = make_posting_kit(SCRIPT, "hinglish", Broken())
    assert kit.source == "offline" and kit.titles and kit.thumbnail_top


@pytest.mark.parametrize("language", list(LANGUAGES))
def test_offline_kit_in_every_language(language):
    kit = make_posting_kit(SCRIPT, language, None)
    assert 1 <= len(kit.titles) <= 3 and all(len(t) <= 100 for t in kit.titles)
    assert kit.pinned_comment and kit.tags and kit.hashtags[0] == "#Shorts"
    hindi_letters = any("ऀ" <= ch <= "ॿ" for ch in kit.titles[0])
    assert hindi_letters == (language == "hindi")
    md = to_markdown(kit)
    for part in ("# Posting kit", kit.titles[0], kit.tags_text, kit.pinned_comment, "AI use"):
        assert part in md


def test_checklist_says_yes_to_ai_disclosure_when_ai_images_were_used():
    assert "**Yes**" in " ".join(make_posting_kit(SCRIPT, "hinglish", None, used_ai_images=True).checklist)
    assert "**No**" in " ".join(make_posting_kit(SCRIPT, "hinglish", None, used_ai_images=False).checklist)


def test_unknown_language_is_rejected():
    with pytest.raises(ValueError):
        make_posting_kit(SCRIPT, "french", None)


# ---------- thumbnail ----------

@pytest.mark.parametrize("with_photo", [True, False])
def test_thumbnail_files(tmp_path, with_photo):
    photo = None
    if with_photo:
        photo = tmp_path / "p.jpg"
        Image.effect_mandelbrot((1200, 800), (-2, -1.5, 1, 1.5), 40).convert("RGB").save(photo)
    png, jpg = make_thumbnail(tmp_path / "out", "MrBeast कैसे", "बना?", photo)
    for f in (png, jpg):
        with Image.open(f) as im:
            assert im.size == (1080, 1920)
    assert jpg.stat().st_size < 2_000_000


def test_thumbnail_photo_prefers_uploads():
    from app.pipeline.short import _thumbnail_photo
    from app.pipeline.visuals import SceneAsset
    from app.render.graphics import GraphicSpec

    g = GraphicSpec()
    assets = [SceneAsset(0, "graphic", None, g, "graphic"), SceneAsset(1, "image", "/a.jpg", g, "openverse"),
              SceneAsset(2, "image", "/b.jpg", g, "upload")]
    assert _thumbnail_photo(assets).path == "/b.jpg"
    assert _thumbnail_photo(assets[:1]) is None
