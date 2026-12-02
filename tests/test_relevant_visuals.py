import subprocess

import httpx
import numpy as np
import pytest
from PIL import Image

from app.media import ffmpeg_exe
from app.pipeline.planner import ScenePlan, plan_scenes
from app.pipeline.scenes import Scene
from app.pipeline.visuals import SceneAsset, VisualResolver, _assign_clip_moments
from app.render.graphics import GraphicSpec
from app.render.media_frames import ClipReader
from app.services.commons import Commons, no_credit_license


# ---------- Wikimedia Commons ----------

def _page(pid, title, license_code, w=1200, h=1600, url=None):
    return {"pageid": pid, "index": pid, "title": f"File:{title}", "imageinfo": [{
        "width": w, "height": h, "thumburl": url or f"https://upload.example/{pid}.jpg", "descriptionurl": f"https://c/{pid}",
        "extmetadata": {"License": {"value": license_code}, "LicenseShortName": {"value": license_code.upper()}}}]}


def test_commons_keeps_only_no_credit_real_photos_of_the_named_person():
    pages = {str(i): p for i, p in enumerate([
        _page(1, "PewDiePie at PAX 2015.jpg", "cc0"),
        _page(2, "PewDiePie 2019.jpg", "cc-by-4.0"),  # needs credit
        _page(3, "Felix Kjellberg stage.jpg", "cc0"),  # name not in title
        _page(4, "PewDiePie logo.png", "cc0"),  # logo
        _page(5, "PewDiePie vs T-Series subscriber graph.png", "pd"),  # chart
        _page(6, "PewDiePie arrested.jpg", "cc0"),  # news incident
        _page(7, "PewDiePie panorama.jpg", "cc0", w=4000, h=900),  # extreme shape
        _page(8, "Pew Die Pie meetup.jpg", "pd"),  # spacing differs: still a match
    ])}
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"query": {"pages": pages}})))
    found = Commons(client).search_person("PewDiePie")
    assert [p.title for p in found] == ["PewDiePie at PAX 2015.jpg", "Pew Die Pie meetup.jpg"]
    assert {p.license for p in found} == {"CC0", "Public domain"}


@pytest.mark.parametrize("code,short,expected", [
    ("cc0", "CC0", "CC0"), ("pd", "Public domain", "Public domain"), ("", "PD-self", "Public domain"),
    ("cc-by-4.0", "CC BY 4.0", None), ("cc-by-sa-4.0", "CC BY-SA 4.0", None),
])
def test_no_credit_license(code, short, expected):
    assert no_credit_license({"License": {"value": code}, "LicenseShortName": {"value": short}}) == expected


# ---------- planner ----------

SCENES = [Scene(0, 0, 4, "PewDiePie ने gaming से शुरुआत की"), Scene(1, 4, 8, "फिर उनकी community बड़ी हुई"),
          Scene(2, 8, 12, "Kai Cenat ने streaming बदली"), Scene(3, 12, 16, "आज सब उन्हें जानते हैं")]
SCRIPT = " ".join(s.text for s in SCENES)


def test_person_must_appear_in_script_and_video_uploads_can_repeat(tmp_path):
    clip, img = tmp_path / "pewdiepie-gameplay.mp4", tmp_path / "photo.png"
    clip.write_bytes(b"x")
    Image.new("RGB", (10, 10)).save(img)

    class FakeGemini:
        def generate_json(self, prompt, schema, **kw):
            assert "person" in schema["properties"]["scenes"]["items"]["properties"]
            assert "SEVERAL scenes" in kw["system"]
            return {"scenes": [
                {"id": 0, "visual": "upload", "upload_index": 0, "person": "PewDiePie", **BASE},
                {"id": 1, "visual": "upload", "upload_index": 0, "person": "Felix Kjellberg", **BASE},  # not in script
                {"id": 2, "visual": "upload", "upload_index": 1, "person": "Kai Cenat", **BASE},
                {"id": 3, "visual": "upload", "upload_index": 1, "person": "", **BASE},  # image reused → not allowed
            ]}

    BASE = {"search_query": "q", "image_prompt": "p", "graphic": {"template": "headline", "headline": "h"}}
    plans = plan_scenes(SCENES, SCRIPT, [clip, img], FakeGemini(), ["photo", "graphic", "upload"])
    assert [p.upload for p in plans[:2]] == [str(clip), str(clip)]  # same clip, two scenes
    assert plans[2].upload == str(img) and plans[3].visual == "photo"
    assert [p.person for p in plans] == ["PewDiePie", "", "Kai Cenat", ""]


# ---------- resolver ----------

class FakePeople:
    def __init__(self, photos):
        self.photos, self.calls = photos, 0

    def search_person(self, person):
        self.calls += 1
        return self.photos.get(person, [])


class FakePhoto:
    def __init__(self, path, pid, source="wikimedia"):
        self.path, self.id, self.title, self.license, self.source, self.landing_url = path, pid, "t", "CC0", source, "u"

    def download(self, client):
        return self.path


class FakeLibrary:
    def __init__(self, photos):
        self.photos = photos

    def search(self, query, portrait=True):
        return self.photos


def _plan(sid, person="", query="laptop"):
    return ScenePlan(sid, "photo", query, "p", GraphicSpec(headline="H"), person=person)


def test_person_photo_first_then_library_and_search_cached(tmp_path):
    face = tmp_path / "face.jpg"
    Image.new("RGB", (800, 1000)).save(face)
    people = FakePeople({"PewDiePie": [FakePhoto(face, "c1")]})
    r = VisualResolver((1080, 1920), stock=[], ai_budget=0, people=people,
                       photos=FakeLibrary([FakePhoto(face, "o1", "stocksnap"), FakePhoto(face, "o2", "stocksnap")]))
    a = r.resolve(_plan(0, "PewDiePie"), SCENES[0])
    b = r.resolve(_plan(1, "PewDiePie"), SCENES[1])
    c = r.resolve(_plan(2, "MrBeast"), SCENES[2])  # no free photo of him → library photo
    assert (a.source, b.source, c.source) == ("wikimedia", "wikimedia", "openverse")
    assert "photo of PewDiePie" in a.note and people.calls == 2  # one search per person


def test_clip_moments_advance_in_story_order_and_wrap(tmp_path):
    clip = tmp_path / "c.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=12",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    scenes = [Scene(i, i * 4.0, i * 4.0 + 4.0, "x") for i in range(4)]
    g = GraphicSpec()
    assets = [SceneAsset(i, "video", str(clip), g, "upload") for i in (2, 0, 3, 1)]  # out of order on purpose
    _assign_clip_moments(assets, scenes)
    starts = {a.scene_id: a.clip_start for a in assets}
    assert [starts[i] for i in range(4)] == [0.0, 5.0, 0.0, 5.0]  # 0-4, 5-9, then wraps (12 s clip)
    single = [SceneAsset(0, "video", str(clip), g, "upload")]
    _assign_clip_moments(single, scenes[:1])
    assert single[0].clip_start is None  # used once: automatic start as before


def test_clip_reader_honours_clip_start(tmp_path):
    clip = tmp_path / "c.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=6",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    ref = ClipReader(clip, (64, 112), 10, 6.0, clip_start=0.0)
    frames = [np.asarray(ref.frame(i / 10), dtype=int) for i in range(40)]
    ref.close()
    r = ClipReader(clip, (64, 112), 10, 2.0, clip_start=3.0)
    first = np.asarray(r.frame(0), dtype=int)
    r.close()
    assert int(np.argmin([np.abs(first - f).mean() for f in frames])) == 30


def test_person_photo_used_at_most_twice_and_never_back_to_back(tmp_path):
    face = tmp_path / "face.jpg"
    Image.new("RGB", (800, 1000)).save(face)
    lib = [FakePhoto(tmp_path / f"lib{i}.jpg", f"o{i}", "stocksnap") for i in range(6)]
    for p in lib:
        Image.new("RGB", (800, 1000)).save(p.path)
    r = VisualResolver((1080, 1920), stock=[], ai_budget=0, people=FakePeople({"Kai Cenat": [FakePhoto(face, "c1")]}),
                       photos=FakeLibrary(lib))
    scenes = [Scene(i, i * 4.0, i * 4.0 + 4.0, "Kai Cenat") for i in range(5)]
    assets = r.resolve_all([_plan(i, "Kai Cenat") for i in range(5)], scenes)
    sources = [a.source for a in assets]
    assert sources.count("wikimedia") == 2
    assert all(not (sources[i] == sources[i + 1] == "wikimedia") for i in range(4))


def test_concurrent_downloads_of_the_same_file_do_not_collide(tmp_path, monkeypatch):
    import threading

    from app.services import http as http_mod

    monkeypatch.setattr(http_mod, "CACHE_DIR", tmp_path)
    started = threading.Barrier(4)

    def handler(req):
        return httpx.Response(200, content=b"x" * 5000)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    results, errors = [], []

    def grab():
        started.wait()
        try:
            results.append(http_mod.cached_download(client, "https://e/x.jpg", "photos", ".img", key="same"))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=grab) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(set(results)) == 1 and results[0].stat().st_size == 5000
