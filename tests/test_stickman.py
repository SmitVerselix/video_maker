"""The Stickman tab: every scene is an AI stick-figure drawing on white."""

import json
import re

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageStat

from app import config, jobs, library
from app.pipeline.planner import ScenePlan, allowed_visuals, offline_stickman_plan, plan_scenes
from app.pipeline.posting import checklist
from app.pipeline.scenes import Scene
from app.pipeline.visuals import VisualResolver
from app.render.graphics import GraphicSpec
from app.render.scene_track import SceneTrack
from app.render.stickman import POSES, StickScene, StickSpec, still
from app.services.http import ServiceError

SCENES = [Scene(0, 0, 3, "MrBeast ने पहला video बनाया"), Scene(1, 3, 6, "फिर 300M subscribers आए"),
          Scene(2, 6, 9, "आपको क्या लगता है?")]
H = {"X-Voidrush": "1"}


# ---------- planning ----------

def test_stickman_allows_only_drawings():
    assert allowed_visuals(True, True, 5, "stickman") == ["stickman"]
    assert allowed_visuals(False, False, 0) == ["photo", "graphic"]  # cinematic unchanged


def test_gemini_stickman_plan_is_validated():
    seen = {}

    class FakeGemini:
        def generate_json(self, prompt, schema, **kw):
            seen.update(schema=schema, system=kw["system"])
            return {"scenes": [
                {"id": 0, "pose": "sit_desk", "expression": "happy", "second": "none", "label": "",
                 "props": [{"icon": "videocam", "place": "hand"}, {"icon": "videocam", "place": "hand"}],
                 "person": "MrBeast"},
                {"id": 1, "pose": "hold_up", "expression": "big_smile", "second": "crowd", "label": "300M+",
                 "props": [{"icon": "emoji_events", "place": "above"}]},
                {"id": 2, "pose": "moonwalk", "expression": "smug", "second": "friend", "label": "999 करोड़",
                 "props": [{"icon": "not-an-icon", "place": "thought"}], "person": "Someone Else"},
            ]}

    plans = plan_scenes(SCENES, " ".join(s.text for s in SCENES), [], FakeGemini(), style="stickman")
    props = seen["schema"]["properties"]["scenes"]["items"]["properties"]
    assert props["pose"]["enum"] == list(POSES) and "stick figure" in seen["system"]
    assert all(p.visual == "stickman" and p.source == "gemini" for p in plans)
    assert plans[0].stick["props"] == [{"icon": "videocam", "place": "hand", "motion": "none"}]  # one per place
    assert plans[0].person == "MrBeast" and plans[2].person == ""  # names must be in the script
    assert plans[1].stick["label"] == "300M+" and plans[1].graphic.headline == "300M+"
    assert plans[2].stick["pose"] == "stand" and plans[2].stick["expression"] == "happy"  # unknown → safe defaults
    assert plans[2].stick["label"] == ""  # 999 isn't in the script
    assert plans[2].stick["props"][0]["icon"] == "star"


def test_offline_stickman_plan():
    plans = offline_stickman_plan(SCENES, " ".join(s.text for s in SCENES))
    assert all(p.visual == "stickman" and p.source == "offline" for p in plans)
    assert plans[1].stick["label"].startswith("300M")  # a number from the script
    assert plans[2].stick["pose"] == "think" and plans[2].stick["props"][0]["place"] == "thought"  # a question


def test_gemini_failure_falls_back_to_offline_stickmen():
    class Broken:
        def generate_json(self, *a, **k):
            raise ServiceError("quota")

    plans = plan_scenes(SCENES, "s", [], Broken(), style="stickman")
    assert all(p.visual == "stickman" and p.source == "offline" for p in plans)


def test_unknown_style_is_rejected():
    with pytest.raises(ValueError):
        plan_scenes(SCENES, "s", [], None, style="anime")


# ---------- drawing ----------

def _assets(spec: StickSpec, n=1):
    plans = [ScenePlan(i, "stickman", "q", "", GraphicSpec("headline", headline="H"), stick=spec.to_dict())
             for i in range(n)]
    scenes = [Scene(i, i * 3.0, i * 3.0 + 3, "x") for i in range(n)]
    return scenes, VisualResolver((1080, 1920), stock=[], ai_budget=0).resolve_all(plans, scenes)


def test_stickman_scenes_need_no_network():
    scenes, assets = _assets(StickSpec("wave"), 3)
    assert all(a.kind == "stickman" and a.source == "stickman" and a.stick["pose"] == "wave" for a in assets)


@pytest.mark.parametrize("size", [(1080, 1920), (1920, 1080)])
def test_every_pose_draws_ink_on_white(size):
    for pose in POSES:
        spec = StickSpec(pose, "shocked", [{"icon": "attach_money", "place": "hand"},
                                           {"icon": "help", "place": "thought"}], "friend", label="300M+")
        frame = StickScene(spec, size, 3.0, seed=1).frame(1.0)
        assert frame.size == size
        lum = frame.convert("L")
        assert ImageStat.Stat(lum).mean[0] > 200  # mostly paper
        assert lum.getextrema()[0] < 40  # with black lines


def test_figures_move_and_props_pop_in():
    scene = StickScene(StickSpec("wave", props=[{"icon": "star", "place": "above"}]), (1080, 1920), 3.0)
    a, b = scene.frame(0.0), scene.frame(0.3)
    assert a.tobytes() != b.tobytes()
    assert [k for _, k in scene.events()] == ["pop"]


def test_scene_track_draws_stickmen_without_darkening():
    scenes, assets = _assets(StickSpec("celebrate", "big_smile"))
    track = SceneTrack(scenes, assets, (1080, 1920), 30)
    assert ImageStat.Stat(track.frame(1.0).convert("L")).mean[0] > 230
    assert track.graphic_events() == []  # no props, no pops


def test_long_labels_fit_the_frame():
    scene = StickScene(StickSpec("stand", label="1 करोड़ subscribers वाला channel"), (1080, 1920), 3.0)
    assert scene.label.width <= round(1080 * 0.92) + 1


def test_still_for_the_thumbnail():
    img = still(StickSpec("point", props=[{"icon": "smartphone", "place": "right"}]), (1280, 720))
    assert img.size == (1280, 720)


def test_checklist_for_cartoons_does_not_demand_ai_disclosure():
    ai_line = next(i for i in checklist("hinglish", False, cartoon=True) if i.startswith("AI use"))
    assert "**No**" in ai_line and "stick-figure" in ai_line


# ---------- the Stickman tab ----------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    submitted = []
    monkeypatch.setattr(jobs, "submit", submitted.append)
    from app.main import app

    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        c.submitted = submitted
        yield c


def test_stickman_tab_page(client):
    html = client.get("/stickman").text
    assert "<h1>Make a Stickman video</h1>" in html
    assert re.search(r'<a href="/stickman" class="active">Stickman</a>', html)
    assert 'const STYLE = "stickman"' in html and 'id="drop"' not in html
    plain = client.get("/").text
    assert "<h1>Make a Short</h1>" in plain and 'const STYLE = "cinematic"' in plain and 'id="drop"' in plain
    assert re.search(r'<a href="/" class="active">Generate</a>', plain)


def test_creating_a_stickman_video(client):
    r = client.post("/api/videos", headers=H, data={"script": "एक कहानी", "visual_style": "stickman"})
    assert r.status_code == 200, r.text
    vid = r.json()["id"]
    req = json.loads((library.videos_dir() / vid / "request.json").read_text())
    assert req["visual_style"] == "stickman" and client.submitted == [vid]
    assert library.get(vid).style == "stickman" and library.get(vid).to_dict()["style"] == "stickman"


def test_stickman_rejects_uploads_and_unknown_styles(client):
    r = client.post("/api/videos", headers=H, data={"script": "x", "visual_style": "stickman"},
                    files=[("media", ("pic.jpg", b"\xff\xd8" + b"0" * 50, "image/jpeg"))])
    assert r.status_code == 400 and "drawn" in r.json()["error"]
    r = client.post("/api/videos", headers=H, data={"script": "x", "visual_style": "anime"})
    assert r.status_code == 400 and "style" in r.json()["error"]


def test_make_again_from_a_stickman_video(client):
    vid = "20261205-120000-stik"
    folder = library.videos_dir() / vid
    jobs.JobRequest(script="Stickman की कहानी", caption_script="roman", visual_style="stickman").save(folder)
    (folder / "meta.json").write_text(json.dumps({"format": "short", "visual_style": "stickman"}))
    library.create(vid, status="done", style="stickman")
    html = client.get(f"/stickman?from={vid}").text
    assert "<h1>Make again · Stickman</h1>" in html and "Stickman की कहानी</textarea>" in html
    assert re.search(r'value="roman" checked', html)
    new = jobs.retry(vid)
    assert library.get(new).style == "stickman"


def test_old_requests_without_a_style_still_load(tmp_path):
    (tmp_path / "request.json").write_text(json.dumps({"script": "x", "video_format": "short"}))
    assert jobs.JobRequest.load(tmp_path).visual_style == "cinematic"
