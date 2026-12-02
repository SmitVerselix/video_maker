"""YouTube account connection: Google OAuth (web client + PKCE), token storage and channel info.

The user uploads their own OAuth client JSON (type "Web application") on the Settings
page, then signs in with Google. Tokens stay on this computer in data/youtube/
(git-ignored, owner-only) and never reach the browser.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import httpx

from app import config
from app.services.http import ServiceError, make_client

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/youtube/v3"
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",  # upload videos, set thumbnails
    "https://www.googleapis.com/auth/youtube.force-ssl",  # subtitles, read channel and video stats
]
CALLBACK_PATH = "/youtube/callback"
STATE_TTL = 600  # seconds a sign-in may take


class YouTubeError(ServiceError):
    """Problem with the YouTube connection. The message is safe to show (no secrets)."""


class LoginExpired(YouTubeError):
    """Google no longer accepts the saved login (e.g. 7-day expiry in Testing mode, or access revoked)."""


def folder() -> Path:
    return config.DATA_DIR / "youtube"


def _client_file() -> Path:
    return folder() / "client_secret.json"


def _token_file() -> Path:
    return folder() / "token.json"


def _channel_file() -> Path:
    return folder() / "channel.json"


def _write_private(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# ---------- OAuth client (credentials file) ----------

@dataclass
class ClientInfo:
    client_id: str
    client_secret: str
    redirect_uris: list[str]
    project_id: str = ""

    @property
    def client_id_hint(self) -> str:
        head = self.client_id.split("-")[0]
        return f"{head[:6]}…{self.client_id[-22:]}" if len(self.client_id) > 30 else self.client_id


def parse_client_json(raw: bytes) -> ClientInfo:
    """Validate an uploaded OAuth client JSON from Google Cloud Console."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise YouTubeError("That file isn't valid JSON. Download it again from Google Cloud Console → Credentials.") from e
    if not isinstance(data, dict):
        raise YouTubeError("That file doesn't look like a Google OAuth client.")
    if data.get("type") == "service_account":
        raise YouTubeError("This is a service account key. YouTube uploads need an OAuth client ID of type "
                           "'Web application' (Credentials → Create credentials → OAuth client ID).")
    if "installed" in data:
        raise YouTubeError("This is a 'Desktop app' client. This app expects a 'Web application' client "
                           "(or tell me and I'll support Desktop clients too).")
    web = data.get("web")
    if not isinstance(web, dict) or not web.get("client_id") or not web.get("client_secret"):
        raise YouTubeError("This doesn't look like a Google OAuth client JSON (no 'web' section with a client ID).")
    return ClientInfo(web["client_id"], web["client_secret"], list(web.get("redirect_uris") or []),
                      web.get("project_id", ""))


def save_client(raw: bytes) -> ClientInfo:
    info = parse_client_json(raw)
    _write_private(_client_file(), json.loads(raw.decode("utf-8")))
    return info


def load_client() -> ClientInfo | None:
    data = _read(_client_file())
    if not data:
        return None
    try:
        return parse_client_json(json.dumps(data).encode())
    except YouTubeError:
        return None


def remove_client() -> None:
    disconnect()
    _client_file().unlink(missing_ok=True)


# ---------- sign-in ----------

_pending: dict[str, tuple[str, str, float]] = {}  # state → (code_verifier, redirect_uri, created)
_pending_lock = threading.Lock()


def redirect_uri_for(host: str) -> str:
    return f"http://{host}{CALLBACK_PATH}"


def start_sign_in(redirect_uri: str) -> str:
    """The Google sign-in URL to send the browser to (with CSRF state and PKCE)."""
    client = load_client()
    if client is None:
        raise YouTubeError("Upload your Google OAuth client JSON first.")
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    now = time.time()
    with _pending_lock:
        for s in [s for s, (_, _, t) in _pending.items() if now - t > STATE_TTL]:
            del _pending[s]
        _pending[state] = (verifier, redirect_uri, now)
    return AUTH_URL + "?" + urlencode({
        "client_id": client.client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })


def finish_sign_in(state: str, code: str, http: httpx.Client | None = None) -> dict:
    """Exchange the code from Google's redirect for tokens; returns the connected channel."""
    with _pending_lock:
        pending = _pending.pop(state, None)
    if pending is None or time.time() - pending[2] > STATE_TTL:
        raise YouTubeError("This sign-in link expired or wasn't started here. Click Connect YouTube again.")
    verifier, redirect_uri, _ = pending
    client = load_client()
    if client is None:
        raise YouTubeError("The Google OAuth client was removed during sign-in.")
    http = http or make_client()
    resp = http.post(TOKEN_URL, data={
        "code": code, "client_id": client.client_id, "client_secret": client.client_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier})
    data = _json(resp)
    if resp.status_code != 200 or "access_token" not in data:
        raise YouTubeError(f"Google didn't accept the sign-in ({data.get('error_description') or data.get('error') or resp.status_code}).")
    granted = set((data.get("scope") or "").split())
    missing = [s.rsplit("/", 1)[-1] for s in SCOPES if s not in granted]
    if missing:
        raise YouTubeError("Sign-in worked but YouTube permissions were not granted (" + ", ".join(missing) +
                           "). Connect again and tick every permission on Google's screen.")
    if not data.get("refresh_token"):
        raise YouTubeError("Google didn't return a long-term login. Remove this app at "
                           "myaccount.google.com/permissions, then connect again.")
    _save_tokens(data)
    return refresh_channel(http)


def _json(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _save_tokens(data: dict, previous: dict | None = None) -> dict:
    token = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or (previous or {}).get("refresh_token"),
        "expires_at": time.time() + float(data.get("expires_in", 3600)) - 60,
        "scope": data.get("scope") or (previous or {}).get("scope", ""),
        "connected_at": (previous or {}).get("connected_at") or time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _write_private(_token_file(), token)
    return token


_refresh_lock = threading.Lock()


def access_token(http: httpx.Client | None = None) -> str:
    """A valid access token, refreshed when needed. Raises LoginExpired if Google refuses the saved login."""
    with _refresh_lock:
        token = _read(_token_file())
        if not token or not token.get("refresh_token"):
            raise YouTubeError("YouTube isn't connected. Go to Settings → YouTube → Connect YouTube.")
        if token.get("expires_at", 0) > time.time():
            return token["access_token"]
        client = load_client()
        if client is None:
            raise YouTubeError("Upload your Google OAuth client JSON again (Settings → YouTube).")
        http = http or make_client()
        try:
            resp = http.post(TOKEN_URL, data={"client_id": client.client_id, "client_secret": client.client_secret,
                                              "refresh_token": token["refresh_token"], "grant_type": "refresh_token"})
        except httpx.HTTPError as e:
            raise YouTubeError(f"Couldn't reach Google ({type(e).__name__}). Check your internet connection.") from e
        data = _json(resp)
        if resp.status_code in (400, 401) and data.get("error") in ("invalid_grant", "unauthorized_client"):
            token["expired"] = True
            _write_private(_token_file(), token)
            raise LoginExpired("Google ended the YouTube login (this happens every 7 days while the app is in "
                               "'Testing' mode, or if access was removed). Click Reconnect YouTube.")
        if resp.status_code != 200 or "access_token" not in data:
            raise YouTubeError(f"Google refused to refresh the login ({data.get('error') or resp.status_code}).")
        return _save_tokens(data, token)["access_token"]


def api_get(path: str, params: dict, http: httpx.Client | None = None) -> dict:
    http = http or make_client()
    resp = http.get(f"{API}/{path}", params=params, headers={"Authorization": f"Bearer {access_token(http)}"})
    data = _json(resp)
    if resp.status_code != 200:
        reason = ((data.get("error") or {}).get("errors") or [{}])[0].get("reason") or resp.status_code
        if reason == "quotaExceeded":
            raise YouTubeError("YouTube's daily API quota is used up; it resets at midnight Pacific Time.")
        raise YouTubeError(f"YouTube API error ({reason}).")
    return data


def refresh_channel(http: httpx.Client | None = None) -> dict:
    """Look up the connected channel (name, picture, subscribers) and remember it for display."""
    data = api_get("channels", {"part": "snippet,statistics", "mine": "true"}, http)
    items = data.get("items") or []
    if not items:
        raise YouTubeError("This Google account has no YouTube channel. Create one, or sign in with the account "
                           "that owns VOIDRUSH.")
    ch = items[0]
    snippet, stats = ch.get("snippet", {}), ch.get("statistics", {})
    thumbs = snippet.get("thumbnails") or {}
    channel = {
        "id": ch.get("id"), "title": snippet.get("title", ""), "handle": snippet.get("customUrl", ""),
        "thumbnail": (thumbs.get("medium") or thumbs.get("default") or {}).get("url", ""),
        "subscribers": None if stats.get("hiddenSubscriberCount") else int(stats.get("subscriberCount", 0)),
        "videos": int(stats.get("videoCount", 0)),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _write_private(_channel_file(), channel)
    return channel


def disconnect(http: httpx.Client | None = None) -> None:
    """Revoke the login at Google (best effort) and forget it here."""
    token = _read(_token_file())
    if token and token.get("refresh_token"):
        try:
            (http or make_client()).post(REVOKE_URL, data={"token": token["refresh_token"]})
        except httpx.HTTPError:
            pass  # forgetting it locally is what matters
    _token_file().unlink(missing_ok=True)
    _channel_file().unlink(missing_ok=True)


def status(host: str) -> dict:
    """Everything the Settings page shows. Never includes secrets or tokens."""
    client = load_client()
    token = _read(_token_file())
    redirect = redirect_uri_for(host)
    return {
        "client": None if client is None else {
            "client_id_hint": client.client_id_hint, "project_id": client.project_id,
            "redirect_uris": client.redirect_uris, "redirect_ok": redirect in client.redirect_uris,
        },
        "redirect_uri": redirect,
        "connected": bool(token and token.get("refresh_token")) and not (token or {}).get("expired"),
        "expired": bool(token and token.get("expired")),
        "connected_at": (token or {}).get("connected_at"),
        "channel": _read(_channel_file()),
    }
