import json
import re
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, jobs, library, youtube_posts
from app.services import youtube
from app.services import youtube_upload as yt

WEB = {"web": {"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "s", "redirect_uris": []}}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(jobs, "submit", lambda vid: None)
    monkeypatch.setattr(youtube_posts, "submit", lambda pid: None)  # tests call run_post directly
    monkeypatch.setattr(yt, "CHUNK", 1000)
    youtube.save_client(json.dumps(WEB).encode())
    youtube._save_tokens({"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "scope": " ".join(youtube.SCOPES)})
    (tmp_path / "data" / "youtube" / "channel.json").write_text(json.dumps({"id": "UC1", "title": "VOIDRUSH"}))


class FakeYouTube:
    """Scripted stand-in for YouTube's API."""

    def __init__(self, processing=("processing", "succeeded"), thumbnail=200, drop_at=None, stats=None):
        self.received = bytearray()
        self.total = 0
        self.processing = list(processing)
        self.thumbnail = thumbnail
        self.drop_at = drop_at  # raise a network error once when this offset is reached
        self.stats = stats or {}
        self.calls = []
        self.meta = None

    def __call__(self, req: httpx.Request):
        self.calls.append((req.method, req.url.path))
        assert req.headers.get("Authorization") == "Bearer at"
        if req.url.host == "upload.fake":
            rng = req.headers["Content-Range"]
            if rng.startswith("bytes */"):
                return self._progress()
            a, b, total = map(int, re.match(r"bytes (\d+)-(\d+)/(\d+)", rng).groups())
            self.total = total
            if self.drop_at is not None and a >= self.drop_at:
                self.drop_at = None
                raise httpx.ConnectError("network dropped")
            assert a == len(self.received), "upload must continue exactly where YouTube says"
            self.received += req.content
            return self._progress()
        if req.url.path == "/upload/youtube/v3/videos":
            self.meta = json.loads(req.content)
            return httpx.Response(200, headers={"Location": "https://upload.fake/session1"})
        if req.url.path == "/youtube/v3/videos" and "processingDetails" in req.url.params["part"]:
            state = self.processing.pop(0) if len(self.processing) > 1 else self.processing[0]
            return httpx.Response(200, json={"items": [{"processingDetails": {"processingStatus": state}, "status": {}}]})
        if req.url.path == "/youtube/v3/videos":
            ids = req.url.params["id"].split(",")
            return httpx.Response(200, json={"items": [{"id": i, **self.stats[i]} for i in ids if i in self.stats]})
        if req.url.path == "/upload/youtube/v3/thumbnails/set":
            if self.thumbnail == 403:
                return httpx.Response(403, json={"error": {"errors": [{"reason": "forbidden"}]}})
            return httpx.Response(200, json={})
        if req.url.path == "/upload/youtube/v3/captions":
            body = req.content.decode()
            assert '"videoId": "VID1"' in body and "00:00:01,000" in body
            return httpx.Response(200, json={"id": "cap1"})
        return httpx.Response(404)

    def _progress(self):
        if self.total and len(self.received) >= self.total:
            return httpx.Response(200, json={"id": "VID1"})
        headers = {"Range": f"bytes=0-{len(self.received) - 1}"} if self.received else {}
        return httpx.Response(308, headers=headers)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


def make_video(vid="20261202-180000-vvvv", long=False):
    folder = library.videos_dir() / vid
    folder.mkdir(parents=True)
    (folder / "video.mp4").write_bytes(bytes(range(256)) * 13)  # 3328 bytes → 4 chunks of 1000
    (folder / "thumbnail.jpg").write_bytes(b"\xff\xd8thumb")
    if long:
        (folder / "captions.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nनमस्ते\n", encoding="utf-8")
    (folder / "posting.json").write_text(json.dumps({"titles": ["MrBeast ki kahani 🤯", "Two", "Three"],
                                                    "description": "Desc #Shorts", "tags_text": "mrbeast, voidrush"}))
    (folder / "meta.json").write_text(json.dumps({"format": "long" if long else "short", "visual_sources": {}}))
    library.create(vid, status="done", video_format="long" if long else "short")
    library.update(vid, title="MrBeast ki kahani")
    return vid


def req(**kw):
    base = dict(title="MrBeast ki kahani 🤯", description="Desc", tags=["mrbeast"], made_for_kids=False, synthetic=False)
    return youtube_posts.validate(youtube_posts.PostRequest(**{**base, **kw}))


# ---------- validation ----------

def test_validation_rules():
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    ok = youtube_posts.validate(youtube_posts.PostRequest(title="  A <b>bold</b>   title ", made_for_kids=False,
                                                          synthetic=False, tags=["a", "A", "#b"]), now)
    assert ok.title == "A ‹b›bold‹/b› title" and ok.tags == ["a", "b"] and ok.publish_at is None
    later = youtube_posts.validate(youtube_posts.PostRequest(title="t", made_for_kids=False, synthetic=True,
                                                             visibility="unlisted", publish_at="2026-12-03T18:30:00+05:30"), now)
    assert later.publish_at == "2026-12-03T13:00:00Z" and later.visibility == "private"
    for bad, needle in [(dict(title="x" * 101), "100"), (dict(title=" "), "Add a title"),
                        (dict(made_for_kids=None), "made for kids"), (dict(synthetic=None), "AI-generated"),
                        (dict(publish_at="2026-12-02T12:01:00Z"), "future"), (dict(publish_at="soon"), "valid date"),
                        (dict(description="x" * 5001), "5,000"), (dict(visibility="friends"), "Public")]:
        with pytest.raises(youtube_posts.PostError, match=needle):
            youtube_posts.validate(youtube_posts.PostRequest(**{**dict(title="t", made_for_kids=False, synthetic=False), **bad}), now)


def test_metadata_for_scheduled_upload():
    meta = yt.video_metadata("T", "D", ["a"], "24", "hi", "public", "2026-12-03T13:00:00Z", False, True)
    assert meta["status"] == {"privacyStatus": "private", "publishAt": "2026-12-03T13:00:00Z",
                              "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True, "embeddable": True}
    assert meta["snippet"]["defaultLanguage"] == "hi" and meta["snippet"]["categoryId"] == "24"


# ---------- upload protocol ----------

def test_chunked_upload_resumes_after_network_drop(tmp_path):
    f = tmp_path / "v.mp4"
    data = bytes(range(256)) * 13
    f.write_bytes(data)
    fake = FakeYouTube(drop_at=2000)
    http = fake.client()
    session = yt.start_session({"snippet": {}}, len(data), http)
    seen = []
    res = yt.upload_video(session, f, http, seen.append, sleep=lambda s: None)
    assert res["id"] == "VID1" and bytes(fake.received) == data
    assert seen[-1] == 1.0 and seen == sorted(seen)
    assert any(m == "PUT" for m, _ in fake.calls)


def test_upload_errors_are_explained(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 10)
    gone = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(410)))
    with pytest.raises(youtube.YouTubeError, match="session expired"):
        yt.upload_video("https://upload.fake/s", f, gone, sleep=lambda s: None)
    quota = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
        403, json={"error": {"errors": [{"reason": "quotaExceeded"}]}})))
    with pytest.raises(youtube.YouTubeError, match="quota is used up"):
        yt.start_session({}, 10, quota)


def test_processing_wait():
    yt.wait_until_processed("VID1", FakeYouTube(processing=("processing", "processing", "succeeded")).client(), sleep=lambda s: None)
    with pytest.raises(youtube.YouTubeError, match="couldn't process"):
        yt.wait_until_processed("VID1", FakeYouTube(processing=("failed",)).client(), sleep=lambda s: None)
    with pytest.raises(youtube.YouTubeError, match="still processing"):
        yt.wait_until_processed("VID1", FakeYouTube(processing=("processing",)).client(), timeout=0, sleep=lambda s: None)


# ---------- the worker ----------

def test_post_now_end_to_end(monkeypatch):
    vid = make_video()
    fake = FakeYouTube()
    post = youtube_posts.create(vid, req())
    youtube_posts.run_post(post["id"], http=fake.client(), sleep=lambda s: None)
    p = youtube_posts.get(post["id"])
    assert (p["status"], p["youtube_id"], p["progress"], p["warnings"]) == ("published", "VID1", 1.0, [])
    assert p["url"] == "https://youtu.be/VID1" and library.get(vid).posted
    assert fake.meta["status"]["privacyStatus"] == "public" and fake.meta["snippet"]["title"] == "MrBeast ki kahani 🤯"
    assert ("POST", "/upload/youtube/v3/thumbnails/set") in fake.calls
    assert ("POST", "/upload/youtube/v3/captions") not in fake.calls  # Shorts have no .srt


def test_scheduled_long_video_with_unverified_channel_then_retry():
    vid = make_video(long=True)
    later = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    post = youtube_posts.create(vid, req(publish_at=later))
    fake = FakeYouTube(thumbnail=403)
    youtube_posts.run_post(post["id"], http=fake.client(), sleep=lambda s: None)
    p = youtube_posts.get(post["id"])
    assert p["status"] == "scheduled" and fake.meta["status"]["publishAt"].endswith("Z")
    assert len(p["warnings"]) == 1 and "verified channel" in p["warnings"][0]
    assert ("POST", "/upload/youtube/v3/captions") in fake.calls
    # channel verified later → Retry sets the thumbnail without uploading the video again
    fake2 = FakeYouTube()
    youtube_posts.retry(post["id"])
    youtube_posts.run_post(post["id"], http=fake2.client(), sleep=lambda s: None)
    assert not any(path == "/upload/youtube/v3/videos" for _, path in fake2.calls)
    assert youtube_posts.get(post["id"])["warnings"] == [] and youtube_posts.get(post["id"])["status"] == "scheduled"


def test_failed_upload_and_restart_recovery():
    vid = make_video()
    post = youtube_posts.create(vid, req())
    broken = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
        403, json={"error": {"errors": [{"reason": "uploadLimitExceeded"}]}})))
    youtube_posts.run_post(post["id"], http=broken, sleep=lambda s: None)
    p = youtube_posts.get(post["id"])
    assert p["status"] == "failed" and "upload limit" in p["error"] and not library.get(vid).posted
    youtube_posts._update(post["id"], status="uploading")
    youtube_posts.startup_sync()
    assert "Interrupted" in youtube_posts.get(post["id"])["error"]


# ---------- stats ----------

def test_stats_refresh_detects_live_and_removed():
    a, b = make_video("20261202-180000-aaaa"), make_video("20261202-180000-bbbb")
    pa = youtube_posts.create(a, req())
    pb = youtube_posts.create(b, req())
    youtube_posts._update(pa["id"], status="scheduled", youtube_id="VA")
    youtube_posts._update(pb["id"], status="published", youtube_id="VB")
    fake = FakeYouTube(stats={"VA": {"statistics": {"viewCount": "42", "likeCount": "5", "commentCount": "1"},
                                     "status": {"privacyStatus": "public"}}})
    assert youtube_posts.refresh_stats(http=fake.client()) == 2
    assert youtube_posts.get(pa["id"])["status"] == "published" and youtube_posts.get(pa["id"])["views"] == 42
    assert youtube_posts.get(pb["id"])["status"] == "removed"
    assert youtube_posts.refresh_stats(http=fake.client()) == 0  # throttled: refreshed less than 30 min ago


# ---------- web ----------

@pytest.fixture
def client():
    from app.main import app

    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        yield c


def test_review_page_and_post_api(client):
    vid = make_video()
    page = client.get(f"/videos/{vid}/youtube").text
    assert "Post to YouTube" in page and "MrBeast ki kahani 🤯" in page and "Posting to <b>VOIDRUSH</b>" in page
    assert 'name="kids" value="no">' in page and "checked" not in page.split('name="kids"')[1][:20]  # nothing preselected
    body = {"title": "T", "made_for_kids": False, "synthetic": False}
    assert client.post(f"/api/videos/{vid}/youtube", json={"title": "T"}).status_code == 400  # kids/AI not chosen
    r = client.post(f"/api/videos/{vid}/youtube", json=body)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    assert client.post(f"/api/videos/{vid}/youtube", json=body).status_code == 409  # already uploading
    youtube_posts._update(r.json()["id"], status="published", youtube_id="V9")
    dup = client.post(f"/api/videos/{vid}/youtube", json=body)
    assert dup.status_code == 409 and "already on YouTube" in dup.json()["detail"]
    assert client.post(f"/api/videos/{vid}/youtube", json={**body, "allow_duplicate": True}).status_code == 200
    assert client.get(f"/api/videos/{vid}").json()["youtube"]["status"] == "queued"
    assert client.get("/api/videos").json()["videos"][0]["youtube"] is not None


def test_posting_requires_connection_and_shows_expired_banner(client, tmp_path):
    vid = make_video()
    youtube.disconnect(httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))))
    r = client.post(f"/api/videos/{vid}/youtube", json={"title": "T", "made_for_kids": False, "synthetic": False})
    assert r.status_code == 400 and "Connect YouTube" in r.json()["detail"]
    assert "isn't connected" in client.get(f"/videos/{vid}/youtube").text
    youtube._save_tokens({"access_token": "a", "refresh_token": "r", "expires_in": 1})
    tok = json.loads((youtube.folder() / "token.json").read_text())
    tok["expired"] = True
    (youtube.folder() / "token.json").write_text(json.dumps(tok))
    assert "Google ended the YouTube login" in client.get("/library").text
