"""Stickman screenplays in any format: reading, voicing, planning and drawing."""

from pathlib import Path

import numpy as np
import pytest
from PIL import ImageStat

from app.audio import sfx
from app.audio.synth import SR
from app.pipeline import dialogue
from app.pipeline.captions import _line_width, group_words
from app.pipeline.align import CaptionWord
from app.pipeline.planner import plan_scenes
from app.pipeline.scenes import Scene
from app.pipeline.screenplay import (NARRATOR, Character, Line, Screenplay, ScriptScene, assign_voices, clean_text,
                                     detect_language, looks_like_screenplay, parse_offline, parse_screenplay)
from app.pipeline.tts import Word
from app.render.stickman import StickScene, StickSpec, skeleton
from app.services.http import ServiceError
from app.brand import theme

EXAMPLE = """Scene 1: Stickman is sleeping peacefully.

🎙️ Narrator: "Every morning, Stickman promises to wake up early!"

Scene 2: Alarm rings loudly.

Stickman: "Just 5 more minutes..."

Scene 3: The alarm rings again. Stickman throws it away.

🎙️ Narrator: "But today, something unexpected happens!"

Scene 4: His alarm clock grows legs and starts chasing him!

Stickman: "BRO! WHY IS MY ALARM ANGRY?!"

Ending: Stickman runs away while the alarm chases him.

Text: "Never disrespect your alarm! 😂"
"""

HINDI = """[सीन 1 – ऑफिस]
राहुल (गुस्से में) - ये report कहाँ है?
प्रिया: मैंने कल ही भेज दी थी!
सूत्रधार: और फिर राहुल को पता चला कि गलती उसी की थी।
[सीन 2]
राहुल: Sorry प्रिया... चाय पियोगी?
टेक्स्ट: Boss vs Employee 😂
"""

CHAT = """Person 1: Bhai tu kal party mein kyun nahi aaya?
Person 2: Yaar mummy ne mana kar diya
Person 1: Toh bata deta, hum ghar aa jaate!
Person 2: Isliye toh nahi bataya 😂
"""

PLAIN = Path("samples/day01_mrbeast.txt").read_text(encoding="utf-8")


# ---------- reading ----------

def test_plain_narration_is_not_a_screenplay():
    assert not looks_like_screenplay(PLAIN) and parse_offline(PLAIN) is None
    assert looks_like_screenplay(EXAMPLE) and looks_like_screenplay(HINDI) and looks_like_screenplay(CHAT)


def test_example_script():
    sp = parse_offline(EXAMPLE)
    assert [s.direction for s in sp.scenes][0] == "Stickman is sleeping peacefully."
    assert [(ln.speaker, ln.text) for s in sp.scenes for ln in s.lines] == [
        (NARRATOR, "Every morning, Stickman promises to wake up early!"), ("Stickman", "Just 5 more minutes..."),
        (NARRATOR, "But today, something unexpected happens!"), ("Stickman", "BRO! WHY IS MY ALARM ANGRY?!")]
    assert sp.scenes[-1].lines == [] and sp.scenes[-1].on_screen == "Never disrespect your alarm!"
    assert sp.main == "Stickman" and sp.language == "english"


def test_hindi_names_dashes_and_bracket_headings():
    sp = parse_offline(HINDI)
    assert sp.language == "hindi" and sp.main == "राहुल"
    lines = [(ln.speaker, ln.text) for s in sp.scenes for ln in s.lines]
    assert lines[0] == ("राहुल", "ये report कहाँ है?") and lines[1] == ("प्रिया", "मैंने कल ही भेज दी थी!")
    assert lines[2][0] == NARRATOR
    assert sp.scenes[0].direction.startswith("ऑफिस") and "गुस्से में" in sp.scenes[0].direction  # (parenthetical)
    assert sp.scenes[-1].on_screen == "Boss vs Employee"


def test_long_dialogue_gets_new_shots():
    sp = parse_offline(CHAT)
    assert sp.language == "hinglish" and [len(s.lines) for s in sp.scenes] == [2, 2]
    assert {c.name for c in sp.cast} == {"Person 1", "Person 2"}
    assert sp.cast[0].look != sp.cast[1].look  # easy to tell apart


def test_clean_text_and_language():
    assert clean_text('🎙️ "Hello there!" 😂') == "Hello there!"
    assert detect_language("ये report कहाँ है") == "hindi"
    assert detect_language("Bhai tu kal kyun nahi aaya yaar") == "hinglish"
    assert detect_language("Every morning he wakes up early") == "english"


class FakeGemini:
    def __init__(self, data=None, fail=False):
        self.data, self.fail, self.calls = data, fail, 0

    def generate_json(self, prompt, schema, **kw):
        self.calls += 1
        if self.fail:
            raise ServiceError("busy")
        return self.data


def test_gemini_reading_is_validated():
    data = {"structured": True, "language": "hinglish", "cast": [
        {"name": "Rahul", "gender": "male", "kind": "person", "look": "cap"}],
        "scenes": [{"direction": "office", "on_screen": "😂", "lines": [
            {"speaker": "Rahul", "text": '"Kya hua?"', "speak": "क्या हुआ?"},
            {"speaker": "Priya", "text": "Kuch nahi", "speak": ""},
            {"speaker": "Narrator", "text": "Aur phir...", "speak": "Aur phir..."}]}]}
    sp = parse_screenplay(EXAMPLE, FakeGemini(data))
    assert sp.source == "gemini" and [c.name for c in sp.cast] == ["Rahul", "Priya"]  # Priya added
    lines = sp.scenes[0].lines
    assert lines[0].text == "Kya hua?" and lines[0].speak == "क्या हुआ?"
    assert lines[2].speaker == NARRATOR and lines[2].speak == ""  # same as text
    assert sp.scenes[0].on_screen == ""


def test_gemini_says_plain_or_fails():
    assert parse_screenplay(EXAMPLE, FakeGemini({"structured": False, "cast": [], "scenes": []})) is None
    assert parse_screenplay(EXAMPLE, FakeGemini(fail=True)).source == "offline"
    g = FakeGemini(fail=True)
    assert parse_screenplay(PLAIN, g) is None and g.calls == 0  # plain narration: Gemini isn't even asked


def test_voices():
    sp = Screenplay([], [Character("Stickman"), Character("Mom", "female"), Character("Alarm", kind="object")],
                    "english")
    v = assign_voices(sp, "hi-IN-MadhurNeural")
    assert v[NARRATOR].voice == "en-IN-PrabhatNeural"  # English script: the Indian English twin of Madhur
    assert len({(x.voice, x.pitch) for x in v.values()}) == 4  # everyone sounds different
    assert v["Mom"].voice.endswith("Neural") and "Neerja" in v["Mom"].voice
    assert v["Alarm"].pitch >= 20
    hindi = assign_voices(Screenplay([], [Character("A"), Character("B")], "hindi"), "hi-IN-MadhurNeural")
    assert all(x.voice.startswith("hi-IN") for x in hindi.values()) and len({(x.voice, x.pitch) for x in hindi.values()}) == 3


# ---------- voicing ----------

def test_voice_screenplay_timeline(tmp_path, monkeypatch):
    calls = []

    def fake_synth(text, out, voice, rate="+0%", attempts=3, pitch="+0Hz"):
        calls.append((text, voice, pitch))
        Path(out).write_bytes(b"x")
        return [Word(w, 0.4 * i, 0.4 * i + 0.35) for i, w in enumerate(text.split())]

    def fake_tighten(mp3, words, wav, **kw):
        return words, 0.0

    monkeypatch.setattr(dialogue, "synthesize", fake_synth)
    monkeypatch.setattr(dialogue, "tighten_pauses", fake_tighten)
    monkeypatch.setattr(dialogue, "decode_mono", lambda p: np.zeros(int(SR * 1.2), dtype=np.float32))
    sp = parse_offline(EXAMPLE)
    v = dialogue.voice_screenplay(sp, tmp_path, "hi-IN-MadhurNeural", 15)
    assert len(v.scenes) == 5 and v.scenes[0].start == 0
    assert all(a.end == b.start for a, b in zip(v.scenes, v.scenes[1:]))
    assert v.scenes[-1].text == "Never disrespect your alarm!"
    assert v.scenes[-1].duration >= dialogue.SILENT_SCENE + dialogue.ON_SCREEN_HOLD  # no speech: holds
    assert "Bro! Why Is My Alarm Angry?!" in [c[0] for c in calls]  # shouted words aren't spelled out
    speakers = {c[0]: (c[1], c[2]) for c in calls}
    assert speakers["Just 5 more minutes..."] != speakers["Every morning, Stickman promises to wake up early!"]
    ends = [w for w in v.words if w.sentence_end]
    assert len(ends) >= 4  # captions never run from one speaker's line into the next
    assert v.stories[1].lines[0].speaker == "Stickman" and v.stories[1].lines[0].start == 0
    assert (tmp_path / "voice.wav").exists()


def test_hinglish_captions_follow_the_voice():
    words = [Word("भाई", 0.0, 0.3), Word("क्या", 0.3, 0.6), Word("हुआ", 0.6, 1.0)]
    out = dialogue._caption_words("Bhai kya hua?", "भाई क्या हुआ?", words, 1.0)
    assert [w.text for w in out] == ["Bhai", "kya", "hua?"] and out[2].start == 0.6


# ---------- planning ----------

def _stories():
    T = dialogue.TimedLine
    return [
        dialogue.SceneStory("Stickman is sleeping peacefully.", "", [T(NARRATOR, "Every morning...", 0, 2)]),
        dialogue.SceneStory("Alarm rings loudly.", "", [T("Stickman", "Just 5 more minutes...", 0, 1.2)]),
        dialogue.SceneStory("Stickman throws the alarm away.", "", []),
        dialogue.SceneStory("His alarm clock grows legs and starts chasing him!", "", [T("Stickman", "BRO!", 0, 1)]),
        dialogue.SceneStory("He runs away.", "Never disrespect your alarm!", []),
    ]


def test_offline_story_plan():
    sp = parse_offline(EXAMPLE)
    scenes = [Scene(i, i * 3.0, i * 3.0 + 3, "x") for i in range(5)]
    plans = plan_scenes(scenes, EXAMPLE, [], None, style="stickman", screenplay=sp, stories=_stories())
    sticks = [p.stick for p in plans]
    assert sticks[0]["pose"] == "sleep"
    assert sticks[1]["pose"] == "sleep"  # still in bed: nothing got him up
    assert sticks[1]["props"][0]["icon"] == "alarm" and sticks[1]["props"][0]["motion"] == "shake"
    assert sticks[1]["talk"] == [[0.0, 1.2, "main"]]
    assert sticks[2]["pose"] == "throw" and sticks[2]["props"][0]["place"] == "hand"
    assert sticks[3]["pose"] == "run" and sticks[3]["props"][0]["place"] == "chase"
    assert sticks[4]["label"] == "Never disrespect your alarm!"


def test_gemini_story_plan_brings_in_whoever_talks():
    sp = Screenplay([], [Character("Rahul", look="glasses"), Character("Priya", "female", look="hair")], "hindi")
    T = dialogue.TimedLine
    stories = [dialogue.SceneStory("office", "", [T("Rahul", "report?", 0, 1), T("Priya", "sent!", 1.3, 2.5)]),
               dialogue.SceneStory("tea", "Boss vs Employee", [T("Rahul", "Sorry Priya", 0, 1.5)])]

    class G:
        def generate_json(self, prompt, schema, **kw):
            assert "direction: office" in prompt and "Priya: sent!" in prompt and "Rahul" in kw["system"]
            return {"scenes": [{"id": 0, "pose": "sit_desk", "expression": "angry", "props": [], "second": "none",
                                "label": "999"},
                               {"id": 1, "pose": "talk", "expression": "happy", "props": [], "second": "none",
                                "label": ""}]}

    scenes = [Scene(0, 0, 3, "a"), Scene(1, 3, 6, "b")]
    plans = plan_scenes(scenes, "script", [], G(), style="stickman", screenplay=sp, stories=stories)
    a, b = plans[0].stick, plans[1].stick
    assert a["second"] == "friend" and a["talk"] == [[0.0, 1.0, "main"], [1.3, 2.5, "friend"]]
    assert a["look"] == "glasses" and a["second_look"] == "hair" and a["label"] == ""  # labels come from the script
    assert b["second"] == "friend" and b["label"] == "Boss vs Employee"  # Priya is named, so she's there


# ---------- drawing ----------

@pytest.mark.parametrize("spec", [
    StickSpec("sleep", props=[{"icon": "alarm", "place": "right", "motion": "shake"}], talk=[[0, 1, "main"]]),
    StickSpec("throw", props=[{"icon": "alarm", "place": "hand"}]),
    StickSpec("run", "shocked", [{"icon": "alarm", "place": "chase"}]),
    StickSpec("talk", second="friend", look="hair", second_look="cap", talk=[[0, 1, "friend"]]),
    StickSpec("point", look="glasses", label="Never disrespect your alarm!"),
])
@pytest.mark.parametrize("size", [(1080, 1920), (1920, 1080)])
def test_story_drawings(spec, size):
    scene = StickScene(spec, size, 3.0, seed=2)
    for t in (0.0, 0.5, 1.5):
        lum = scene.frame(t).convert("L")
        assert ImageStat.Stat(lum).mean[0] > 200 and lum.getextrema()[0] < 40


def test_mouths_move_only_while_talking():
    spec = StickSpec("stand", talk=[[1.0, 2.0, "main"]])
    scene = StickScene(spec, (1080, 1920), 3.0)
    assert scene._talking("main", 0.5) == 0.0 and scene._talking("friend", 1.0) == 0.0
    assert {scene._talking("main", 1.0 + k / 30) for k in range(30)} == {0.0, 1.0}


def test_throw_needs_something_in_hand_and_ringing_makes_sound():
    assert StickSpec("throw", props=[{"icon": "alarm", "place": "right"}]).props[0]["place"] == "hand"
    scene = StickScene(StickSpec("stand", props=[{"icon": "alarm", "place": "right", "motion": "shake"}]),
                       (1080, 1920), 3.0)
    assert [k for _, k in scene.events()].count("ring") >= 2
    assert sfx.sound("ring").shape[0] > 0


def test_captions_never_wider_than_two_lines():
    cfg = theme()["captions"]
    text = "But today, something unexpected happens! Extraordinarily unbelievable"
    words = [CaptionWord(w, i * 0.3, i * 0.3 + 0.3) for i, w in enumerate(text.split())]
    for g in group_words(words):
        for line in g.lines:
            ws = [g.words[i].text for i in line]
            assert len(ws) == 1 or _line_width(ws, cfg) <= cfg["max_width"]


# ---------- backgrounds ----------

from app.render.backdrops import SETTINGS, TIMES, backdrop  # noqa: E402


@pytest.mark.parametrize("size", [(1080, 1920), (1920, 1080), (1280, 720)])
def test_every_background_paints(size):
    g, u = size[1] * 0.55, size[0] * 0.09
    assert backdrop("plain", "day", size, g, u) is None
    for setting in SETTINGS:
        if setting == "plain":
            continue
        for time in TIMES:
            img = backdrop(setting, time, size, g, u)
            assert img.size == size and len(img.resize((8, 8)).getcolors()) > 3  # not a flat colour


def test_figures_stand_out_on_a_background():
    spec = StickSpec("talk", setting="street", time="night", props=[{"icon": "help", "place": "thought"}])
    scene = StickScene(spec, (1080, 1920), 3.0)
    frame = scene.frame(1.5)
    hx, hy = (round(v) for v in skeleton(scene._main_pose(1.5), scene.cx, scene.ground, scene.u)["head"])
    assert frame.getpixel((hx, hy + round(scene.u * 0.15))) == (255, 255, 255)  # a white face, not the night sky
    assert StickSpec("sleep").setting == "bedroom" and StickSpec("stand", setting="moon").setting == "plain"


def test_offline_story_picks_and_keeps_places():
    sp = parse_offline(EXAMPLE)
    scenes = [Scene(i, i * 3.0, i * 3.0 + 3, "x") for i in range(5)]
    plans = plan_scenes(scenes, EXAMPLE, [], None, style="stickman", screenplay=sp, stories=_stories())
    places = [p.stick["setting"] for p in plans]
    assert places[:3] == ["bedroom", "bedroom", "bedroom"] and places[3] == "street"
    assert places[4] == "street"  # "He runs away." names no place: stays where the story was
    assert plans[0].stick["time"] == "night"


def test_gemini_is_asked_for_a_setting():
    seen = {}

    class G:
        def generate_json(self, prompt, schema, **kw):
            seen.update(schema=schema, system=kw["system"])
            return {"scenes": [{"id": 0, "pose": "talk", "expression": "happy", "props": [], "second": "none",
                                "setting": "kitchen", "time": "evening", "label": ""}]}

    plans = plan_scenes([Scene(0, 0, 3, "चाय बनाओ")], "चाय बनाओ", [], G(), style="stickman")
    item = seen["schema"]["properties"]["scenes"]["items"]
    assert "setting" in item["required"] and item["properties"]["setting"]["enum"] == list(SETTINGS)
    assert "kitchen" in seen["system"] and plans[0].stick["setting"] == "kitchen" and plans[0].stick["time"] == "evening"
