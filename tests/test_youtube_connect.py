import base64
import hashlib
import json
import os
import stat
import sys
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.services import youtube

WEB = {"web": {"client_id": "123456789012-abcdefghijklmnopqrstuvwxyz012345.apps.googleusercontent.com",
               "client_secret": "GOCSPX-supersecretvalue", "project_id": "voidrush-test",
               "redirect_uris": ["http://127.0.0.1:8000/youtube/callback"]}}
SCOPE = " ".join(youtube.SCOPES)
CHANNEL = {"items": [{"id": "UC123", "snippet": {"title": "VOIDRUSH", "customUrl": "@voidrush",
                                                 "thumbnails": {"medium": {"url": "https://yt3/p.jpg"}}},
                      "statistics": {"subscriberCount": "1234", "videoCount": "12", "hiddenSubscriberCount": False}}]}


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    youtube._pending.clear()
    return tmp_path


def google(token_response=None, channel=CHANNEL, seen=None):
    seen = seen if seen is not None else []

    def handler(req: httpx.Request):
        seen.append(req)
        if req.url.path == "/token":
            body = token_response if token_response is not None else {
                "access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3599, "scope": SCOPE}
            return httpx.Response(200 if "access_token" in body else 400, json=body)
        if req.url.path == "/revoke":
            return httpx.Response(200)
        if req.url.path.endswith("/channels"):
            assert req.headers["Authorization"].startswith("Bearer ")
            return httpx.Response(200, json=channel)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


# ---------- credentials file ----------

@pytest.mark.parametrize("data,needle", [
    ({"installed": {"client_id": "x", "client_secret": "y"}}, "Desktop app"),
    ({"type": "service_account", "private_key": "k"}, "service account"),
    ({"web": {"client_id": "x"}}, "doesn't look like"),
    ([1, 2], "doesn't look like"),
])
def test_bad_client_files_get_clear_messages(data, needle):
    with pytest.raises(youtube.YouTubeError, match=needle):
        youtube.parse_client_json(json.dumps(data).encode())
    with pytest.raises(youtube.YouTubeError, match="valid JSON"):
        youtube.parse_client_json(b"{not json")


def test_saved_client_is_private_and_status_never_leaks_the_secret(data_dir):
    youtube.save_client(json.dumps(WEB).encode())
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(data_dir / "youtube" / "client_secret.json").st_mode) == 0o600
    st = youtube.status("127.0.0.1:8000")
    assert st["client"]["redirect_ok"] and not st["connected"]
    assert "supersecret" not in json.dumps(st) and WEB["web"]["client_id"] not in json.dumps(st)
    assert youtube.status("localhost:8000")["client"]["redirect_ok"] is False


# ---------- sign-in ----------

def test_sign_in_url_has_state_pkce_offline_access_and_both_scopes():
    youtube.save_client(json.dumps(WEB).encode())
    url = youtube.start_sign_in("http://127.0.0.1:8000/youtube/callback")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert url.startswith(youtube.AUTH_URL)
    assert q["client_id"] == WEB["web"]["client_id"] and q["redirect_uri"].endswith("/youtube/callback")
    assert set(q["scope"].split()) == set(youtube.SCOPES)
    assert q["access_type"] == "offline" and q["code_challenge_method"] == "S256" and len(q["state"]) > 20


def test_finish_sign_in_exchanges_code_with_pkce_and_saves_channel(data_dir):
    youtube.save_client(json.dumps(WEB).encode())
    q = parse_qs(urlparse(youtube.start_sign_in("http://127.0.0.1:8000/youtube/callback")).query)
    seen = []
    channel = youtube.finish_sign_in(q["state"][0], "auth-code", google(seen=seen))
    assert channel["title"] == "VOIDRUSH" and channel["subscribers"] == 1234
    form = parse_qs(seen[0].content.decode())
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest()).rstrip(b"=").decode()
    assert challenge == q["code_challenge"][0] and form["code"] == ["auth-code"]
    st = youtube.status("127.0.0.1:8000")
    assert st["connected"] and st["channel"]["handle"] == "@voidrush"
    with pytest.raises(youtube.YouTubeError, match="expired or wasn't started"):  # state is single-use
        youtube.finish_sign_in(q["state"][0], "auth-code", google())


@pytest.mark.parametrize("token,needle", [
    ({"access_token": "a", "refresh_token": "r", "scope": youtube.SCOPES[0]}, "permissions were not granted"),
    ({"access_token": "a", "scope": SCOPE}, "long-term login"),
    ({"error": "invalid_grant", "error_description": "Bad Request"}, "didn't accept"),
])
def test_sign_in_problems(token, needle):
    youtube.save_client(json.dumps(WEB).encode())
    q = parse_qs(urlparse(youtube.start_sign_in("http://127.0.0.1:8000/youtube/callback")).query)
    with pytest.raises(youtube.YouTubeError, match=needle):
        youtube.finish_sign_in(q["state"][0], "c", google(token_response=token))
    assert not youtube.status("127.0.0.1:8000")["connected"] or needle == "permissions were not granted"


def test_channel_missing_is_explained():
    youtube.save_client(json.dumps(WEB).encode())
    q = parse_qs(urlparse(youtube.start_sign_in("http://x/youtube/callback")).query)
    with pytest.raises(youtube.YouTubeError, match="no YouTube channel"):
        youtube.finish_sign_in(q["state"][0], "c", google(channel={"items": []}))


# ---------- tokens ----------

def _connect():
    youtube.save_client(json.dumps(WEB).encode())
    youtube._save_tokens({"access_token": "old", "refresh_token": "rt-1", "expires_in": 3600, "scope": SCOPE})


def test_access_token_refreshes_when_expired(data_dir):
    _connect()
    tok = json.loads((data_dir / "youtube" / "token.json").read_text())
    tok["expires_at"] = time.time() - 5
    (data_dir / "youtube" / "token.json").write_text(json.dumps(tok))
    assert youtube.access_token(google(token_response={"access_token": "fresh", "expires_in": 3599})) == "fresh"
    saved = json.loads((data_dir / "youtube" / "token.json").read_text())
    assert saved["refresh_token"] == "rt-1"  # Google doesn't resend it on refresh; we keep it


def test_expired_login_is_reported_and_shown(data_dir):
    _connect()
    tok = json.loads((data_dir / "youtube" / "token.json").read_text())
    tok["expires_at"] = 0
    (data_dir / "youtube" / "token.json").write_text(json.dumps(tok))
    with pytest.raises(youtube.LoginExpired, match="7 days"):
        youtube.access_token(google(token_response={"error": "invalid_grant"}))
    st = youtube.status("127.0.0.1:8000")
    assert st["expired"] and not st["connected"]


def test_disconnect_revokes_and_forgets(data_dir):
    _connect()
    seen = []
    youtube.disconnect(google(seen=seen))
    assert any(r.url.path == "/revoke" for r in seen)
    assert not (data_dir / "youtube" / "token.json").exists()
    assert youtube.status("127.0.0.1:8000")["client"] is not None  # the client file stays


# ---------- routes ----------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    from app.main import app

    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        yield c


def test_routes_upload_connect_and_callback_errors(client):
    assert client.post("/api/youtube/client", files={"file": ("c.json", json.dumps(WEB))}).status_code == 415
    r = client.post("/api/youtube/client", headers={"X-Voidrush": "1"}, files={"file": ("c.json", json.dumps(WEB))})
    assert r.status_code == 200 and r.json()["client"]["redirect_ok"]
    bad = client.post("/api/youtube/client", headers={"X-Voidrush": "1"}, files={"file": ("c.json", "{}")})
    assert bad.status_code == 400
    go = client.get("/youtube/connect", follow_redirects=False)
    assert go.status_code == 303 and go.headers["location"].startswith("https://accounts.google.com/")
    cancelled = client.get("/youtube/callback?error=access_denied", follow_redirects=False)
    assert "cancelled" in cancelled.headers["location"] or "cancelled" in client.get(cancelled.headers["location"]).text
    forged = client.get("/youtube/callback?state=forged&code=x", follow_redirects=False)
    assert "yt_error" in forged.headers["location"]
    page = client.get("/settings?yt_error=Something+went+wrong").text
    assert 'id="youtube"' in page and "Something went wrong" in page and "supersecret" not in page
    assert client.get("/youtube/connect", headers={"Host": "evil.example"}).status_code == 403
