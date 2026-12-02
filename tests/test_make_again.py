import json
import re

import pytest
from fastapi.testclient import TestClient

from app import config, jobs, library

H = {"X-Voidrush": "1"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    submitted = []
    monkeypatch.setattr(jobs, "submit", submitted.append)
    yield submitted


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        yield c


def made_with_web(vid="20261202-160000-aaaa"):
    folder = library.videos_dir() / vid
    (folder / "uploads").mkdir(parents=True)
    (folder / "uploads" / "01-mrbeast-clip.mp4").write_bytes(b"clip" * 100)
    (folder / "uploads" / "02-photo.png").write_bytes(b"png" * 100)
    jobs.JobRequest(script="MrBeast की कहानी <b>bold</b>", voice="hi-IN-SwaraNeural", caption_script="roman",
                    post_language="mixed", options={"music": False}, uploads=["01-mrbeast-clip.mp4", "02-photo.png"],
                    video_format="long", voice_speed=25).save(folder)
    (folder / "meta.json").write_text(json.dumps({"format": "long", "voice_speed": 25}))
    library.create(vid, status="done", video_format="long")
    library.update(vid, title="MrBeast ki kahani")
    return vid


def test_make_again_form_is_prefilled(client):
    vid = made_with_web()
    html = client.get(f"/?from={vid}").text
    assert "<h1>Make again</h1>" in html and f'href="/videos/{vid}"' in html
    assert "MrBeast की कहानी &lt;b&gt;bold&lt;/b&gt;</textarea>" in html  # script prefilled and escaped
    assert re.search(r'value="long" checked', html) and re.search(r'value="roman" checked', html)
    assert re.search(r'<option value="hi-IN-SwaraNeural" selected>', html)
    assert re.search(r'<option value="25" selected>', html) and re.search(r'<option value="mixed" selected>', html)
    assert re.search(r'data-option="music" >', html) and re.search(r'data-option="intro" checked>', html)
    assert "01-mrbeast-clip.mp4" in html and "Make video again" in html


def test_plain_generate_page_is_empty(client):
    html = client.get("/").text
    assert "<h1>Make a Short</h1>" in html and "</textarea>" in html and "Make video again" not in html
    assert "<h1>Make a Short</h1>" in client.get("/?from=does-not-exist").text


def test_make_again_keeps_chosen_files_and_adds_new_ones(client, isolated):
    vid = made_with_web()
    r = client.post("/api/videos", headers=H, data={
        "script": "नई script", "video_format": "short", "caption_script": "devanagari", "post_language": "hinglish",
        "voice_speed": "15", "reuse_from": vid,
        "keep_uploads": json.dumps(["01-mrbeast-clip.mp4", "../../data/library.db", "missing.mp4"]),
    }, files=[("media", ("new pic.jpg", b"\xff\xd8" + b"0" * 50, "image/jpeg"))])
    assert r.status_code == 200, r.text
    new = library.videos_dir() / r.json()["id"]
    req = json.loads((new / "request.json").read_text())
    assert req["uploads"] == ["01-mrbeast-clip.mp4", "02-new-pic.jpg"]  # kept first, removed photo gone
    assert (new / "uploads" / "01-mrbeast-clip.mp4").read_bytes() == b"clip" * 100
    assert not (new / "uploads" / "02-photo.png").exists()
    assert (req["script"], req["video_format"], req["voice_speed"]) == ("नई script", "short", 15)
    assert isolated == [r.json()["id"]] and library.get(r.json()["id"]).format == "short"


def test_make_again_unchanged_reuses_everything(client):
    vid = made_with_web()
    r = client.post("/api/videos", headers=H, data={
        "script": "MrBeast की कहानी <b>bold</b>", "video_format": "long", "caption_script": "roman",
        "post_language": "mixed", "voice": "hi-IN-SwaraNeural", "voice_speed": "25", "reuse_from": vid,
        "options": json.dumps({"music": False}),
        "keep_uploads": json.dumps(["01-mrbeast-clip.mp4", "02-photo.png"])})
    new = json.loads((library.videos_dir() / r.json()["id"] / "request.json").read_text())
    old = json.loads((library.videos_dir() / vid / "request.json").read_text())
    assert new == old


def test_make_again_from_unknown_video_is_rejected(client):
    r = client.post("/api/videos", headers=H, data={"script": "x", "reuse_from": "nope-0000"})
    assert r.status_code == 400 and "no longer exists" in r.json()["error"]


def test_prefill_for_command_line_videos_uses_meta_and_script(client):
    vid = "20261202-170000-cli0"
    folder = library.videos_dir() / vid
    folder.mkdir(parents=True)
    (folder / "script.txt").write_text("Kai Cenat की कहानी", encoding="utf-8")
    (folder / "meta.json").write_text(json.dumps({"format": "short", "caption_script": "roman", "voice_speed": 0,
                                                  "post_language": "hindi", "options": {"outro": False}}))
    library.create(vid, status="done")
    html = client.get(f"/?from={vid}").text
    assert "Kai Cenat की कहानी</textarea>" in html
    assert re.search(r'value="roman" checked', html) and re.search(r'<option value="0" selected>', html)
    assert re.search(r'<option value="hindi" selected>', html) and re.search(r'data-option="outro" >', html)
