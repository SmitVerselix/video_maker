"""VOIDRUSH Video Maker web app: Generate, Library, video pages, Settings and Status."""

from __future__ import annotations

import json
import re
import shutil
from urllib.parse import urlencode
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import jobs, library, settings_store, youtube_posts
from app.services import youtube
from app.brand import theme
from app.config import get_settings
from app.doctor import online_service_checks, run_checks
from app.pipeline.planner import IMAGE_EXTS, VIDEO_EXTS, VISUAL_STYLES
from app.pipeline.posting import LANGUAGES
from app.pipeline.tts import VOICES

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
MAX_SCRIPT_CHARS = 30000  # ~20 minutes of narration (long videos)
MAX_UPLOADS = 10
MAX_UPLOAD_BYTES = 300 * 1024 * 1024  # per file
MEDIA_FILES = {"video.mp4": "video/mp4", "thumbnail.jpg": "image/jpeg", "thumbnail.png": "image/png",
               "captions.srt": "application/x-subrip"}
OPTION_KEYS = ("intro", "outro", "music", "sfx", "watermark", "progress_bar")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    library.startup_sync()
    youtube_posts.startup_sync()
    yield


app = FastAPI(title="VOIDRUSH Video Maker", lifespan=lifespan)


def same_origin(request: Request) -> None:
    """Block requests from other websites (CSRF) and from other host names (DNS rebinding).

    State-changing requests must come from our own pages: either JSON, or carrying the
    X-Voidrush header. Another website can't send either cross-site without a CORS
    preflight, which we never allow.
    """
    host = request.headers.get("host", "")
    hostname = host.split("]")[0] + "]" if host.startswith("[") else host.rsplit(":", 1)[0]
    if hostname not in LOCAL_HOSTS | {get_settings().host}:
        raise HTTPException(403, "Forbidden host")
    origin = request.headers.get("origin")
    if origin is not None and origin != f"http://{host}":
        raise HTTPException(403, "Cross-site request blocked")
    if request.method in ("POST", "DELETE", "PUT", "PATCH"):
        is_json = request.headers.get("content-type", "").startswith("application/json")
        if not is_json and request.headers.get("x-voidrush") != "1":
            raise HTTPException(415, "Send JSON")


def _page(request: Request, name: str, page: str, **ctx) -> HTMLResponse:
    yt_expired = youtube.status("127.0.0.1")["expired"]  # shows a "Reconnect YouTube" banner on every page
    return TEMPLATES.TemplateResponse(request, name, {"page": page, "youtube_expired": yt_expired, **ctx})


def _defaults() -> dict:
    s = get_settings()
    b, a = theme().get("branding", {}), theme().get("audio", {})
    return {
        "script": "", "video_format": "short", "uploads": [], "visual_style": "cinematic",
        "voice": s.default_voice, "voice_speed": s.voice_speed, "caption_script": s.default_caption_script,
        "post_language": s.default_post_language,
        "options": {"intro": b.get("intro", True), "outro": b.get("outro", True), "music": a.get("music", True),
                    "sfx": a.get("sfx", True), "watermark": b.get("watermark", True),
                    "progress_bar": b.get("progress_bar", True)},
    }


def _existing_uploads(folder: Path) -> list[dict]:
    """The user's files saved with a video, for showing (and keeping) on the Make again form."""
    up = folder / "uploads"
    if not up.is_dir():
        return []
    out = []
    for f in sorted(up.iterdir()):
        if f.is_file() and f.suffix.lower() in IMAGE_EXTS | VIDEO_EXTS:
            label = re.sub(r"^\d+-", "", f.name)
            out.append({"name": f.name, "label": label, "size": f.stat().st_size,
                        "kind": "video" if f.suffix.lower() in VIDEO_EXTS else "image"})
    return out


def _prefill(v: library.Video) -> dict:
    """Everything a previous video was made with, so Make again starts from it.
    Order of truth: today's defaults < what the video actually used (meta.json) < what was asked (request.json)."""
    d = _defaults()
    meta = _read_json(v.folder / "meta.json") or {}
    req = _read_json(v.folder / "request.json") or {}
    used = {"voice": meta.get("voice"), "voice_speed": meta.get("voice_speed"),
            "caption_script": meta.get("caption_script"), "post_language": meta.get("post_language"),
            "video_format": meta.get("format") or v.format, "visual_style": meta.get("visual_style") or v.style}
    asked = {k: req.get(k) for k in ("voice", "voice_speed", "caption_script", "post_language", "video_format",
                                     "visual_style")}
    for source in (used, asked):
        d.update({k: val for k, val in source.items() if val not in (None, "")})
    d["options"] = {**d["options"], **(meta.get("options") or {}), **(req.get("options") or {})}
    d["options"] = {k: bool(d["options"].get(k, True)) for k in OPTION_KEYS}
    try:
        script_file = (v.folder / "script.txt").read_text(encoding="utf-8").strip()
    except OSError:
        script_file = ""
    d["script"] = req.get("script") or script_file
    d["uploads"] = _existing_uploads(v.folder)
    return d


# ---------- pages ----------

def _make_page(request: Request, style: str, source_id: str | None) -> HTMLResponse:
    s = get_settings()
    source = library.get(source_id) if source_id else None
    defaults = _prefill(source) if source else _defaults()
    page = "stickman" if style == "stickman" else "generate"
    return _page(request, "generate.html", page, width=860, voices=VOICES, languages=LANGUAGES, defaults=defaults,
                 source=source.to_dict() if source else None, style=style,
                 max_chars=MAX_SCRIPT_CHARS, max_uploads=MAX_UPLOADS, has_gemini=bool(s.gemini_api_key),
                 accept=",".join(sorted(IMAGE_EXTS | VIDEO_EXTS)))


@app.get("/", response_class=HTMLResponse)
def generate_page(request: Request, source_id: str | None = Query(None, alias="from")):
    """The Generate page; with ?from=<video id> it is pre-filled from that video (Make again)."""
    return _make_page(request, "cinematic", source_id)


@app.get("/stickman", response_class=HTMLResponse)
def stickman_page(request: Request, source_id: str | None = Query(None, alias="from")):
    """The Stickman tab: every scene drawn as a stick-figure cartoon. ?from=<video id> = Make again."""
    return _make_page(request, "stickman", source_id)


@app.get("/library", response_class=HTMLResponse)
def library_page(request: Request):
    return _page(request, "library.html", "library", width=1080, videos=_with_youtube(library.list_videos()))


@app.get("/videos/{video_id}", response_class=HTMLResponse)
def video_page(request: Request, video_id: str):
    v = library.get(video_id)
    if v is None:
        return RedirectResponse("/library", status_code=303)
    return _page(request, "video.html", "library", width=1080, video=_video_details(v))


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, yt: str = "", yt_error: str = ""):
    return _page(request, "settings.html", "settings", fields=settings_store.describe(),
                 youtube=youtube.status(_host(request)), yt_message=yt, yt_error=yt_error[:300])


def _host(request: Request) -> str:
    return request.headers.get("host", f"127.0.0.1:{get_settings().port}")


def _local_host_only(request: Request) -> None:
    """For page visits (no JSON): only our own host names (blocks DNS-rebinding tricks)."""
    host = _host(request)
    hostname = host.split("]")[0] + "]" if host.startswith("[") else host.rsplit(":", 1)[0]
    if hostname not in LOCAL_HOSTS | {get_settings().host}:
        raise HTTPException(403, "Forbidden host")


# ---------- YouTube connection ----------

@app.get("/api/youtube/status", dependencies=[Depends(same_origin)])
def youtube_status(request: Request):
    return youtube.status(_host(request))


@app.post("/api/youtube/client", dependencies=[Depends(same_origin)])
async def youtube_upload_client(request: Request, file: UploadFile = File(...)):
    raw = await file.read(65_537)
    if len(raw) > 65_536:
        return JSONResponse({"error": "That file is too big to be a Google OAuth client JSON."}, status_code=400)
    try:
        youtube.save_client(raw)
    except youtube.YouTubeError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return youtube.status(_host(request))


@app.delete("/api/youtube/client", dependencies=[Depends(same_origin)])
def youtube_remove_client(request: Request):
    youtube.remove_client()
    return youtube.status(_host(request))


@app.get("/youtube/connect", dependencies=[Depends(_local_host_only)])
def youtube_connect(request: Request):
    try:
        url = youtube.start_sign_in(youtube.redirect_uri_for(_host(request)))
    except youtube.YouTubeError as e:
        return RedirectResponse("/settings?" + urlencode({"yt_error": str(e)}) + "#youtube", status_code=303)
    return RedirectResponse(url, status_code=303)


@app.get("/youtube/callback", dependencies=[Depends(_local_host_only)])
def youtube_callback(state: str = "", code: str = "", error: str = ""):
    """Google sends the browser back here after sign-in. Protected by the one-time `state` value."""
    if error:
        msg = "You cancelled the Google sign-in." if error == "access_denied" else f"Google sign-in failed ({error})."
        return RedirectResponse("/settings?" + urlencode({"yt_error": msg}) + "#youtube", status_code=303)
    try:
        youtube.finish_sign_in(state, code)
    except youtube.YouTubeError as e:
        return RedirectResponse("/settings?" + urlencode({"yt_error": str(e)}) + "#youtube", status_code=303)
    return RedirectResponse("/settings?yt=connected#youtube", status_code=303)


@app.post("/api/youtube/disconnect", dependencies=[Depends(same_origin)])
def youtube_disconnect(request: Request):
    youtube.disconnect()
    return youtube.status(_host(request))


@app.post("/api/youtube/refresh", dependencies=[Depends(same_origin)])
def youtube_refresh(request: Request):
    try:
        youtube.refresh_channel()
    except youtube.YouTubeError as e:
        return JSONResponse({"error": str(e), **youtube.status(_host(request))}, status_code=400)
    return youtube.status(_host(request))


@app.get("/status", response_class=HTMLResponse)
def status_page(request: Request):
    return _page(request, "status.html", "status", checks=run_checks(online=False))


# ---------- video API ----------

def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _video_details(v: library.Video) -> dict:
    d = v.to_dict()
    d["queue_position"] = jobs.queue_position(v.id)
    d["youtube"] = youtube_posts.summary(youtube_posts.latest_for(v.id))
    if v.status == "done":
        meta = _read_json(v.folder / "meta.json") or {}
        d["posting"] = _read_json(v.folder / "posting.json")
        d["warnings"] = meta.get("warnings", [])
        d["meta"] = {k: meta.get(k) for k in ("duration", "scenes", "words", "voice", "caption_script",
                                               "post_language", "visual_sources", "render_seconds", "gemini_model",
                                               "format")}
    try:
        d["script"] = (v.folder / "script.txt").read_text(encoding="utf-8").strip()
    except OSError:
        req = _read_json(v.folder / "request.json") or {}
        d["script"] = req.get("script", "")
    return d


def _get_or_404(video_id: str) -> library.Video:
    v = library.get(video_id)
    if v is None:
        raise HTTPException(404, "Video not found")
    return v


def _safe_name(index: int, filename: str) -> str | None:
    ext = Path(filename or "").suffix.lower()
    if ext not in IMAGE_EXTS | VIDEO_EXTS:
        return None
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(filename).stem).strip("-")[:40] or "file"
    return f"{index:02d}-{stem}{ext}"


@app.post("/api/videos", dependencies=[Depends(same_origin)])
async def create_video(
    script: str = Form(...),
    voice: str = Form(""),
    caption_script: str = Form("devanagari"),
    post_language: str = Form("hinglish"),
    options: str = Form("{}"),
    video_format: str = Form("short"),
    voice_speed: int | None = Form(None),
    visual_style: str = Form("cinematic"),
    reuse_from: str = Form(""),
    keep_uploads: str = Form("[]"),
    media: list[UploadFile] = File(default_factory=list),
):
    script = script.strip()
    if not script:
        return JSONResponse({"error": "Paste a script first."}, status_code=400)
    if len(script) > MAX_SCRIPT_CHARS:
        return JSONResponse({"error": f"The script is too long (max {MAX_SCRIPT_CHARS} characters)."}, status_code=400)
    if voice and voice not in VOICES:
        return JSONResponse({"error": "Unknown voice."}, status_code=400)
    if caption_script not in ("devanagari", "roman"):
        return JSONResponse({"error": "Unknown caption style."}, status_code=400)
    if post_language not in LANGUAGES:
        return JSONResponse({"error": "Unknown posting language."}, status_code=400)
    if video_format not in ("short", "long"):
        return JSONResponse({"error": "Unknown format."}, status_code=400)
    if voice_speed is not None and not -50 <= voice_speed <= 100:
        return JSONResponse({"error": "Voice speed must be between -50 and 100."}, status_code=400)
    if visual_style not in VISUAL_STYLES:
        return JSONResponse({"error": "Unknown visual style."}, status_code=400)
    try:
        opts = {k: bool(v) for k, v in json.loads(options or "{}").items() if k in OPTION_KEYS}
    except (json.JSONDecodeError, AttributeError):
        return JSONResponse({"error": "Invalid options."}, status_code=400)
    files = [f for f in media if f.filename]
    # Make again: files kept from the previous video (only names that really exist in its uploads folder)
    kept: list[Path] = []
    if reuse_from:
        previous = library.get(reuse_from)
        if previous is None:
            return JSONResponse({"error": "The video you're making again no longer exists."}, status_code=400)
        try:
            wanted = {str(n) for n in json.loads(keep_uploads or "[]")}
        except (json.JSONDecodeError, TypeError):
            return JSONResponse({"error": "Invalid list of kept files."}, status_code=400)
        kept = [previous.folder / "uploads" / u["name"] for u in _existing_uploads(previous.folder)
                if u["name"] in wanted]
    if visual_style == "stickman" and (files or kept):
        return JSONResponse({"error": "Stickman videos are drawn scene by scene, so they can't use your own "
                                      "clips or images."}, status_code=400)
    if len(files) + len(kept) > MAX_UPLOADS:
        return JSONResponse({"error": f"Too many files (max {MAX_UPLOADS})."}, status_code=400)

    video_id = library.new_id()
    folder = library.videos_dir() / video_id
    saved: list[str] = []
    for i, src in enumerate(kept, start=1):
        original = re.sub(r"^\d+-", "", src.name)  # drop the old position number
        name = f"{i:02d}-{original}"
        (folder / "uploads").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, folder / "uploads" / name)
        saved.append(name)
    try:
        for i, f in enumerate(files, start=len(kept) + 1):
            name = _safe_name(i, f.filename)
            if name is None:
                raise ValueError(f"{f.filename}: only images ({', '.join(sorted(IMAGE_EXTS))}) and videos "
                                 f"({', '.join(sorted(VIDEO_EXTS))}) are supported.")
            target = folder / "uploads" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            with target.open("wb") as out:
                while chunk := await f.read(1 << 20):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise ValueError(f"{f.filename} is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
                    out.write(chunk)
            saved.append(name)
    except ValueError as e:
        shutil.rmtree(folder, ignore_errors=True)
        return JSONResponse({"error": str(e)}, status_code=400)

    jobs.JobRequest(script=script, voice=voice or None, caption_script=caption_script, post_language=post_language,
                    options=opts, uploads=saved, video_format=video_format, voice_speed=voice_speed,
                    visual_style=visual_style).save(folder)
    library.create(video_id, video_format=video_format, style=visual_style)
    jobs.submit(video_id)
    return {"id": video_id, "url": f"/videos/{video_id}"}


def _with_youtube(videos: list[library.Video]) -> list[dict]:
    posts = youtube_posts.latest_for_all()
    return [v.to_dict() | {"youtube": youtube_posts.summary(posts.get(v.id))} for v in videos]


@app.get("/api/videos")
def list_videos_api(posted: bool | None = None, q: str = ""):
    return {"videos": _with_youtube(library.list_videos(posted, q.strip()))}


@app.get("/api/videos/{video_id}")
def get_video_api(video_id: str):
    return _video_details(_get_or_404(video_id))


class PostedUpdate(BaseModel):
    posted: bool = Field(...)


@app.post("/api/videos/{video_id}/posted", dependencies=[Depends(same_origin)])
def set_posted_api(video_id: str, body: PostedUpdate):
    _get_or_404(video_id)
    library.set_posted(video_id, body.posted)
    return library.get(video_id).to_dict()


@app.post("/api/videos/{video_id}/posting", dependencies=[Depends(same_origin)])
def regenerate_posting_api(video_id: str):
    """Make the titles, description, tags and thumbnail again without re-rendering the video."""
    from app.pipeline.short import rebuild_posting_kit

    v = _get_or_404(video_id)
    if v.status != "done":
        raise HTTPException(409, "The video isn't finished yet.")
    if not all((v.folder / f).exists() for f in ("script.txt", "meta.json", "scenes.json")):
        raise HTTPException(400, "This video was made by an older version; click Make again instead.")
    try:
        kit = rebuild_posting_kit(v.folder)
    except Exception as e:  # noqa: BLE001 - show the reason on the page
        raise HTTPException(500, f"Couldn't make the posting kit: {str(e)[:300]}") from e
    if kit.titles:
        library.update(video_id, title=kit.titles[0])
    details = _video_details(library.get(video_id))
    details["posting_source"] = kit.source
    return details


# ---------- posting to YouTube ----------

@app.get("/videos/{video_id}/youtube", response_class=HTMLResponse)
def youtube_post_page(request: Request, video_id: str):
    v = library.get(video_id)
    if v is None or v.status != "done":
        return RedirectResponse(f"/videos/{video_id}" if v else "/library", status_code=303)
    meta = _read_json(v.folder / "meta.json") or {}
    posting = _read_json(v.folder / "posting.json") or {}
    cartoon = meta.get("visual_style") == "stickman"
    used_ai = (meta.get("visual_sources") or {}).get("pollinations", 0) > 0 and not cartoon
    return _page(request, "youtube_post.html", "library", width=900, video=v.to_dict(), posting=posting,
                 categories=youtube_posts.CATEGORIES, used_ai_images=used_ai, cartoon=cartoon,
                 has_thumbnail=(v.folder / "thumbnail.jpg").exists(), has_srt=(v.folder / "captions.srt").exists(),
                 yt=youtube.status(_host(request)), previous=youtube_posts.summary(youtube_posts.already_posted(video_id)))


class YouTubePostIn(BaseModel):
    title: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    category_id: str = "24"
    language: str = "hi"
    visibility: str = "public"
    publish_at: str | None = None
    made_for_kids: bool | None = None
    synthetic: bool | None = None
    thumbnail: bool = True
    captions: bool = True
    allow_duplicate: bool = False


@app.post("/api/videos/{video_id}/youtube", dependencies=[Depends(same_origin)])
def post_to_youtube(request: Request, video_id: str, body: YouTubePostIn):
    v = _get_or_404(video_id)
    if v.status != "done":
        raise HTTPException(409, "The video isn't finished yet.")
    if not youtube.status(_host(request))["connected"]:
        raise HTTPException(400, "Connect YouTube first (Settings → YouTube).")
    latest = youtube_posts.latest_for(video_id)
    if latest and latest["status"] in youtube_posts.ACTIVE:
        raise HTTPException(409, "This video is already being uploaded.")
    if youtube_posts.already_posted(video_id) and not body.allow_duplicate:
        raise HTTPException(409, "This video is already on YouTube. Tick 'Upload again anyway' to post a second copy.")
    try:
        req = youtube_posts.validate(youtube_posts.PostRequest(**body.model_dump(exclude={"allow_duplicate"})))
    except youtube_posts.PostError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return youtube_posts.summary(youtube_posts.create(video_id, req))


@app.get("/api/videos/{video_id}/youtube")
def youtube_post_status(video_id: str):
    _get_or_404(video_id)
    return {"youtube": youtube_posts.summary(youtube_posts.latest_for(video_id))}


@app.post("/api/youtube/posts/{post_id}/retry", dependencies=[Depends(same_origin)])
def retry_youtube_post(post_id: int):
    try:
        return youtube_posts.summary(youtube_posts.retry(post_id))
    except KeyError as e:
        raise HTTPException(404, "Upload not found") from e
    except youtube_posts.PostError as e:
        raise HTTPException(409, str(e)) from e


@app.post("/api/youtube/stats", dependencies=[Depends(same_origin)])
def refresh_youtube_stats(force: bool = False):
    """Called by the Library page; refreshes at most every 30 minutes unless forced."""
    try:
        refreshed = youtube_posts.refresh_stats(force=force)
    except youtube.YouTubeError as e:
        return JSONResponse({"error": str(e), "refreshed": 0}, status_code=200)
    return {"refreshed": refreshed, "posts": {k: youtube_posts.summary(p) for k, p in youtube_posts.latest_for_all().items()}}


@app.post("/api/videos/{video_id}/retry", dependencies=[Depends(same_origin)])
def retry_api(video_id: str):
    v = _get_or_404(video_id)
    if not (v.folder / "request.json").exists():
        raise HTTPException(400, "This video was made from the command line; paste its script on the Generate page.")
    new_id = jobs.retry(video_id)
    return {"id": new_id, "url": f"/videos/{new_id}"}


@app.delete("/api/videos/{video_id}", dependencies=[Depends(same_origin)])
def delete_api(video_id: str):
    v = _get_or_404(video_id)
    if v.status in ("queued", "running"):
        raise HTTPException(409, "This video is still being made. Delete it when it's finished.")
    library.delete(video_id)
    return {"deleted": video_id}


@app.get("/media/{video_id}/{name}")
def media(video_id: str, name: str, download: bool = False):
    v = _get_or_404(video_id)
    if name not in MEDIA_FILES:
        raise HTTPException(404, "Not found")
    path = v.folder / name
    if not path.exists():
        raise HTTPException(404, "Not found")
    filename = f"voidrush-{video_id}-{name}" if download else None
    return FileResponse(path, media_type=MEDIA_FILES[name], filename=filename)


# ---------- health + settings API ----------

@app.get("/api/health")
def health(online: bool = False):
    checks = run_checks(online=online)
    return {"ok": all(c.ok for c in checks if c.required), "checks": [asdict(c) for c in checks]}


class SettingsUpdate(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)


@app.get("/api/settings", dependencies=[Depends(same_origin)])
def get_settings_api():
    return {"fields": settings_store.describe()}


@app.post("/api/settings", dependencies=[Depends(same_origin)])
def save_settings(update: SettingsUpdate):
    try:
        changed = settings_store.save(update.values, update.clear)
    except settings_store.SettingsError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"changed": changed, "fields": settings_store.describe()}


@app.post("/api/settings/test", dependencies=[Depends(same_origin)])
def test_settings():
    checks = online_service_checks()
    return {"checks": [asdict(c) for c in checks]}
