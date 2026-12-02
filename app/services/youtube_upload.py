"""YouTube uploads: resumable video upload, processing wait, thumbnail, subtitles, stats.

Implements YouTube's resumable upload protocol directly: the file goes up in 8 MB
chunks; after a network hiccup we ask YouTube how much arrived and continue from there.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from app.services.youtube import YouTubeError, access_token, api_get

UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
CHUNK = 8 * 1024 * 1024  # must be a multiple of 256 KB
MAX_FAILURES = 6

_MESSAGES = {
    "quotaExceeded": "YouTube's daily API quota is used up; it resets at midnight Pacific Time (about 1:30 PM IST).",
    "uploadLimitExceeded": "YouTube says this channel reached its upload limit for now. Try again later.",
    "forbidden": "YouTube refused the request for this channel.",
    "invalidTitle": "YouTube rejected the title (max 100 characters; no < or >).",
    "invalidDescription": "YouTube rejected the description (max 5000 bytes; no < or >).",
    "invalidTags": "YouTube rejected the tags (max 500 characters in total).",
    "invalidPublishAt": "YouTube rejected the schedule time (it must be in the future).",
    "invalidCategoryId": "YouTube rejected the category.",
    "unauthorized": "YouTube didn't accept the login. Reconnect YouTube in Settings.",
    "youtubeSignupRequired": "This Google account has no YouTube channel.",
}


def upload_client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(300.0, connect=20.0), follow_redirects=True)


def _reason(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        return ((err.get("errors") or [{}])[0].get("reason")) or err.get("status") or str(resp.status_code)
    except (ValueError, AttributeError):
        return str(resp.status_code)


def _fail(resp: httpx.Response, what: str) -> YouTubeError:
    reason = _reason(resp)
    return YouTubeError(_MESSAGES.get(reason, f"{what} failed ({reason})."))


def _auth(http: httpx.Client) -> dict:
    return {"Authorization": f"Bearer {access_token(http)}"}


# ---------- video ----------

def video_metadata(title: str, description: str, tags: list[str], category_id: str, language: str,
                   visibility: str, publish_at: str | None, made_for_kids: bool, synthetic: bool) -> dict:
    status = {"privacyStatus": "private" if publish_at else visibility, "selfDeclaredMadeForKids": made_for_kids,
              "containsSyntheticMedia": synthetic, "embeddable": True}
    if publish_at:
        status["publishAt"] = publish_at  # YouTube makes it public at this time
    return {"snippet": {"title": title, "description": description, "tags": tags, "categoryId": category_id,
                        "defaultLanguage": language, "defaultAudioLanguage": language},
            "status": status}


def start_session(meta: dict, size: int, http: httpx.Client) -> str:
    resp = http.post(f"{UPLOAD_API}/videos", params={"uploadType": "resumable", "part": "snippet,status"},
                     json=meta, headers={**_auth(http), "X-Upload-Content-Type": "video/mp4",
                                         "X-Upload-Content-Length": str(size)})
    if resp.status_code != 200 or "location" not in resp.headers:
        raise _fail(resp, "Starting the upload")
    return resp.headers["location"]


def _query(session: str, size: int, http: httpx.Client) -> tuple[int, dict | None]:
    """Ask YouTube how much of the file it has: (next offset, finished video resource or None)."""
    resp = http.put(session, headers={**_auth(http), "Content-Range": f"bytes */{size}", "Content-Length": "0"})
    if resp.status_code in (200, 201):
        return size, resp.json()
    if resp.status_code == 308:
        rng = resp.headers.get("range")
        return (int(rng.split("-")[1]) + 1 if rng else 0), None
    if resp.status_code in (404, 410):
        raise YouTubeError("The upload session expired. Click Retry to upload again.")
    raise _fail(resp, "Resuming the upload")


def upload_video(session: str, path: Path, http: httpx.Client, progress: Callable[[float], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> dict:
    """Send the file in chunks; returns YouTube's video resource (with its id)."""
    size = path.stat().st_size
    offset, failures = 0, 0
    with path.open("rb") as f:
        while True:
            f.seek(offset)
            chunk = f.read(CHUNK)
            headers = {**_auth(http), "Content-Range": f"bytes {offset}-{offset + len(chunk) - 1}/{size}"}
            try:
                resp = http.put(session, content=chunk, headers=headers)
            except httpx.HTTPError:
                resp = None
            if resp is not None and resp.status_code in (200, 201):
                if progress:
                    progress(1.0)
                return resp.json()
            if resp is not None and resp.status_code == 308:
                rng = resp.headers.get("range")
                offset = int(rng.split("-")[1]) + 1 if rng else 0
                failures = 0
                if progress:
                    progress(offset / size)
                continue
            if resp is not None and resp.status_code not in (408, 429, 500, 502, 503, 504):
                if resp.status_code in (404, 410):
                    raise YouTubeError("The upload session expired. Click Retry to upload again.")
                raise _fail(resp, "Uploading the video")
            failures += 1  # network hiccup or temporary server error: wait, ask where we are, continue
            if failures > MAX_FAILURES:
                raise YouTubeError("The upload kept failing (network problem?). Click Retry: it continues where it stopped.")
            sleep(min(60, 2 ** failures))
            try:
                offset, done = _query(session, size, http)
            except httpx.HTTPError:
                continue
            if done is not None:
                if progress:
                    progress(1.0)
                return done


def wait_until_processed(video_id: str, http: httpx.Client, timeout: float = 1200, interval: float = 10,
                         sleep: Callable[[float], None] = time.sleep) -> None:
    """Thumbnails can only be set once YouTube has processed the video."""
    deadline = time.monotonic() + timeout
    while True:
        data = api_get("videos", {"part": "processingDetails,status", "id": video_id}, http)
        items = data.get("items") or []
        if items:
            details = items[0].get("processingDetails") or {}
            state = details.get("processingStatus")
            if state == "succeeded":
                return
            if state in ("failed", "terminated"):
                reason = details.get("processingFailureReason") or state
                raise YouTubeError(f"YouTube couldn't process the video ({reason}).")
            if (items[0].get("status") or {}).get("uploadStatus") == "rejected":
                raise YouTubeError(f"YouTube rejected the video ({items[0]['status'].get('rejectionReason', 'unknown')}).")
        if time.monotonic() > deadline:
            raise YouTubeError("YouTube is still processing the video. Use Retry later to set the thumbnail.")
        sleep(interval)


def set_thumbnail(video_id: str, image: Path, http: httpx.Client) -> None:
    content_type = "image/png" if image.suffix.lower() == ".png" else "image/jpeg"
    resp = http.post(f"{UPLOAD_API}/thumbnails/set", params={"videoId": video_id, "uploadType": "media"},
                     content=image.read_bytes(), headers={**_auth(http), "Content-Type": content_type})
    if resp.status_code == 403 and _reason(resp) == "forbidden":
        raise YouTubeError("Custom thumbnails need a verified channel: verify at youtube.com/verify, then Retry.")
    if resp.status_code != 200:
        raise _fail(resp, "Setting the thumbnail")


def upload_captions(video_id: str, srt: Path, http: httpx.Client, language: str = "hi", name: str = "Hindi") -> None:
    boundary = "voidrush" + secrets.token_hex(8)
    snippet = json.dumps({"snippet": {"videoId": video_id, "language": language, "name": name, "isDraft": False}})
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{snippet}\r\n"
            f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + srt.read_bytes() + \
        f"\r\n--{boundary}--\r\n".encode()
    resp = http.post(f"{UPLOAD_API}/captions", params={"uploadType": "multipart", "part": "snippet"}, content=body,
                     headers={**_auth(http), "Content-Type": f"multipart/related; boundary={boundary}"})
    if resp.status_code != 200:
        raise _fail(resp, "Uploading the subtitles")


def video_stats(ids: list[str], http: httpx.Client) -> dict[str, dict]:
    """views/likes/comments + current privacy for up to 50 videos per call (1 quota unit each call)."""
    out: dict[str, dict] = {}
    for i in range(0, len(ids), 50):
        data = api_get("videos", {"part": "statistics,status", "id": ",".join(ids[i:i + 50])}, http)
        for item in data.get("items") or []:
            st, s = item.get("statistics") or {}, item.get("status") or {}
            out[item["id"]] = {"views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
                               "comments": int(st.get("commentCount", 0)), "privacy": s.get("privacyStatus", ""),
                               "publish_at": s.get("publishAt")}
    return out
