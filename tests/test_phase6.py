import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import config, jobs, library

H = {"X-Voidrush": "1"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    submitted = []
    monkeypatch.setattr(jobs, "submit", submitted.append)  # don't really render in API tests
    yield submitted


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        yield c


def make_done(video_id="20261202-120000-abcd", title="Done video", posted=False):
    folder = library.videos_dir() / video_id
    folder.mkdir(parents=True)
    (folder / "video.mp4").write_bytes(b"\x00" * 5000)
    (folder / "thumbnail.jpg").write_bytes(b"\xff\xd8" + b"\x00" * 100)
    (folder / "script.txt").write_text("नमस्ते दुनिया", encoding="utf-8")
    (folder / "posting.json").write_text(json.dumps({"titles": [title], "description": "d", "tags_text": "a, b",
                                                     "pinned_comment": "c", "instagram_caption": "i", "checklist": ["x"]}))
    (folder / "meta.json").write_text(json.dumps({"duration": 61.2, "warnings": ["check me"], "created": "2026-12-02T12:00:00"}))
    library.create(video_id, status="done")
    library.update(video_id, title=title, duration=61.2, posted=int(posted))
    return video_id


# ---------- library ----------

def test_library_crud_and_filters():
    a = make_done("20261202-100000-aaaa", "First")
    b = make_done("20261202-110000-bbbb", "Second", posted=True)
    assert [v.id for v in library.list_videos()] == [b, a]  # newest first
    assert [v.id for v in library.list_videos(posted=False)] == [a]
    assert [v.id for v in library.list_videos(query="Sec")] == [b]
    library.set_posted(a, True)
    assert library.get(a).posted and library.get(a).posted_at
    assert library.delete(a) and not (library.videos_dir() / a).exists() and library.get(a) is None


@pytest.mark.parametrize("bad", ["../etc", "a/b", "", "x" * 65, "..", "a b"])
def test_invalid_ids_are_rejected(bad):
    assert not library.valid_id(bad) and library.get(bad) is None


def test_startup_sync_fails_interrupted_jobs_and_imports_cli_videos():
    library.create("20261202-090000-run1", status="running")
    folder = library.videos_dir() / "20261202-080000"
    folder.mkdir(parents=True)
    (folder / "video.mp4").write_bytes(b"x")
    (folder / "script.txt").write_text("MrBeast इतना बड़ा YouTuber कैसे बना", encoding="utf-8")
    library.startup_sync()
    assert library.get("20261202-090000-run1").status == "failed"
    imported = library.get("20261202-080000")
    assert imported.status == "done" and imported.title.startswith("MrBeast")


# ---------- jobs ----------

def test_run_job_success_and_failure(monkeypatch):
    import app.pipeline.short as short

    calls = {}

    def fake_make_short(script, **kw):
        calls.update(kw, script=script)
        kw["on_stage"]("render", 0.5)
        return SimpleNamespace(posting=SimpleNamespace(titles=["Great title"]), duration=60.4)

    monkeypatch.setattr(short, "make_short", fake_make_short)
    vid = library.new_id()
    jobs.JobRequest(script="नमस्ते", caption_script="roman", options={"music": False}).save(library.videos_dir() / vid)
    library.create(vid)
    jobs.run_job(vid)
    v = library.get(vid)
    assert (v.status, v.title, v.progress) == ("done", "Great title", 1.0)
    assert calls["caption_script"] == "roman" and calls["options"].music is False

    def boom(*a, **k):
        raise RuntimeError("Edge TTS returned no audio")

    monkeypatch.setattr(short, "make_short", boom)
    vid2 = library.new_id()
    jobs.JobRequest(script="x").save(library.videos_dir() / vid2)
    library.create(vid2)
    jobs.run_job(vid2)
    assert library.get(vid2).status == "failed" and "internet" in library.get(vid2).error


# ---------- API ----------

def test_pages_render(client):
    vid = make_done()
    for url in ("/", "/library", f"/videos/{vid}", "/settings", "/status"):
        r = client.get(url)
        assert r.status_code == 200, url
    assert client.get("/videos/does-not-exist", follow_redirects=False).status_code == 303


def test_create_video_saves_request_and_safe_uploads(client, isolated):
    r = client.post("/api/videos", headers=H, data={"script": "  नमस्ते दुनिया  ", "caption_script": "roman",
                    "post_language": "hindi", "options": json.dumps({"music": False, "evil": True})},
                    files=[("media", ("../../my clip!!.MP4", b"\x00" * 100, "video/mp4"))])
    assert r.status_code == 200, r.text
    vid = r.json()["id"]
    req = json.loads((library.videos_dir() / vid / "request.json").read_text())
    assert req["script"] == "नमस्ते दुनिया" and req["options"] == {"music": False}
    assert req["uploads"] == ["01-my-clip.mp4"] and (library.videos_dir() / vid / "uploads" / "01-my-clip.mp4").exists()
    assert isolated == [vid] and library.get(vid).status == "queued"


@pytest.mark.parametrize("data,files,needle", [
    ({"script": "   "}, None, "Paste a script"),
    ({"script": "x" * 31000}, None, "too long"),
    ({"script": "ok", "post_language": "french"}, None, "language"),
    ({"script": "ok"}, [("media", ("virus.exe", b"MZ", "application/octet-stream"))], "only images"),
])
def test_create_video_validation(client, data, files, needle):
    r = client.post("/api/videos", headers=H, data=data, files=files)
    assert r.status_code == 400 and needle in r.json()["error"]
    assert not any(library.videos_dir().glob("*")) if library.videos_dir().exists() else True


def test_create_video_requires_our_header_and_origin(client):
    assert client.post("/api/videos", data={"script": "x"}).status_code == 415
    r = client.post("/api/videos", headers={**H, "Origin": "https://evil.example"}, data={"script": "x"})
    assert r.status_code == 403


def test_video_api_posted_retry_delete(client, isolated):
    vid = make_done()
    d = client.get(f"/api/videos/{vid}").json()
    assert d["posting"]["titles"] == ["Done video"] and d["warnings"] == ["check me"] and d["script"]
    assert client.post(f"/api/videos/{vid}/posted", json={"posted": True}).json()["posted"] is True
    assert client.post(f"/api/videos/{vid}/retry", headers=H).status_code == 400  # CLI video: no request.json
    jobs.JobRequest(script="नमस्ते").save(library.videos_dir() / vid)
    new = client.post(f"/api/videos/{vid}/retry", headers=H).json()["id"]
    assert new != vid and isolated[-1] == new
    library.update(new, status="running")
    assert client.delete(f"/api/videos/{new}", headers=H).status_code == 409
    assert client.delete(f"/api/videos/{vid}").status_code == 415  # no header, no JSON
    assert client.delete(f"/api/videos/{vid}", headers=H).status_code == 200 and library.get(vid) is None


def test_media_only_serves_known_files_with_range_support(client):
    vid = make_done()
    assert client.get(f"/media/{vid}/script.txt").status_code == 404
    assert client.get(f"/media/{vid}/..%2Fmeta.json").status_code == 404
    full = client.get(f"/media/{vid}/video.mp4")
    assert full.status_code == 200 and full.headers["content-type"] == "video/mp4"
    part = client.get(f"/media/{vid}/video.mp4", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    dl = client.get(f"/media/{vid}/thumbnail.jpg?download=true")
    assert "attachment" in dl.headers.get("content-disposition", "")


def test_list_api_filters(client):
    make_done("20261202-100000-aaaa", "Alpha")
    make_done("20261202-110000-bbbb", "Beta", posted=True)
    assert [v["title"] for v in client.get("/api/videos?posted=false").json()["videos"]] == ["Alpha"]
    assert [v["title"] for v in client.get("/api/videos?q=bet").json()["videos"]] == ["Beta"]
