import json

import httpx
import pytest

from app.services import pollinations as poll_mod
from app.services.gemini import Gemini
from app.services.http import ServiceError
from app.services.pollinations import Pollinations
from app.services.stock import Pexels, Pixabay, _pick_file


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# ---------- Gemini ----------

def test_gemini_picks_newest_stable_flash_and_parses_json():
    seen = {}

    def handler(req: httpx.Request):
        assert req.headers["x-goog-api-key"] == "k"
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.0-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.5-flash-preview", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-9.0-flash", "supportedGenerationMethods": ["embedContent"]},
            ]})
        seen["path"] = req.url.path
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"text": "thinking...", "thought": True}, {"text": '```json\n{"ok": true}\n```'}]}}]})

    g = Gemini(api_key="k", client=client(handler))
    assert g.generate_json("hi", {"type": "OBJECT"}, system="sys") == {"ok": True}
    assert seen["path"].endswith("/models/gemini-3.0-flash:generateContent")
    assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == "sys"


def test_gemini_configured_model_skips_listing():
    def handler(req):
        assert ":generateContent" in req.url.path and "my-model" in req.url.path
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})

    assert Gemini(api_key="k", model="my-model", client=client(handler)).generate_json("x", {}) == {}


def test_gemini_error_is_service_error_without_key_in_message():
    g = Gemini(api_key="secret-key", model="m", client=client(lambda r: httpx.Response(400, text="bad request")))
    with pytest.raises(ServiceError) as e:
        g.generate_json("x", {})
    assert "secret-key" not in str(e.value)


# ---------- Stock ----------

def test_pick_file_prefers_1080_portrait_over_4k_and_tiny():
    files = [
        {"width": 2160, "height": 3840, "link": "4k", "file_type": "video/mp4"},
        {"width": 540, "height": 960, "link": "sd", "file_type": "video/mp4"},
        {"width": 1080, "height": 1920, "link": "hd", "file_type": "video/mp4"},
    ]
    assert _pick_file(files, portrait=True)["link"] == "hd"


def test_pexels_search_parses_clips():
    def handler(req):
        assert req.headers["Authorization"] == "key"
        assert req.url.params["orientation"] == "portrait"
        return httpx.Response(200, json={"videos": [{
            "id": 7, "duration": 12, "url": "https://pexels.com/video/7", "user": {"name": "Ana"},
            "video_files": [{"width": 1080, "height": 1920, "link": "https://x/7.mp4", "file_type": "video/mp4"}],
        }]})

    (clip,) = Pexels("key", client(handler)).search("city night")
    assert (clip.provider, clip.id, clip.url, clip.duration, clip.author) == ("pexels", "7", "https://x/7.mp4", 12.0, "Ana")


def test_pixabay_puts_portrait_first():
    def handler(req):
        return httpx.Response(200, json={"hits": [
            {"id": 1, "duration": 5, "pageURL": "p1", "user": "u",
             "videos": {"medium": {"url": "l.mp4", "width": 1920, "height": 1080}}},
            {"id": 2, "duration": 5, "pageURL": "p2", "user": "u",
             "videos": {"medium": {"url": "p.mp4", "width": 1080, "height": 1920}, "tiny": {"url": "", "width": 0, "height": 0}}},
        ]})

    clips = Pixabay("key", client(handler)).search("crowd")
    assert [c.id for c in clips] == ["2", "1"]


# ---------- Pollinations ----------

def _jpeg_bytes(w=600, h=1000):
    from io import BytesIO

    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (w, h), (90, 30, 150)).save(buf, "JPEG")
    return buf.getvalue()


def test_pollinations_crops_watermark_and_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(poll_mod, "CACHE_DIR", tmp_path)
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, content=_jpeg_bytes(), headers={"content-type": "image/jpeg"})

    p = Pollinations(client(handler), api_key="k")
    out = p.generate("a dark room", (1080, 1920))
    from PIL import Image
    with Image.open(out) as im:
        assert im.size == (600, 940)  # bottom 6% removed
    assert calls[0].headers["Authorization"] == "Bearer k"
    p.generate("a dark room", (1080, 1920))
    assert len(calls) == 1  # second call served from cache


def test_pollinations_keyless_waits_out_free_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(poll_mod, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(Pollinations, "_next_allowed", 0.0)
    sleeps = []
    monkeypatch.setattr(poll_mod.time, "sleep", sleeps.append)  # same module object as http.time
    responses = iter([
        httpx.Response(402, text='{"error":{"code":"FREE_LIMIT","message":"Retry after 20s"}}'),
        httpx.Response(200, content=_jpeg_bytes(), headers={"content-type": "image/jpeg"}),
    ])
    p = Pollinations(client(lambda r: next(responses)), api_key="")
    assert p.generate("x", (1080, 1920)).exists()
    assert sleeps and max(sleeps) >= 20  # waited out the limit before retrying


def test_pollinations_gives_up_when_wait_too_long(tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(poll_mod, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(Pollinations, "_next_allowed", time.monotonic() + 500)
    p = Pollinations(client(lambda r: httpx.Response(200)), api_key="")
    with pytest.raises(ServiceError, match="free limit"):
        p.generate("y", (1080, 1920))
