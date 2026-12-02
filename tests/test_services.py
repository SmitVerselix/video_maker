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

MODELS = {"models": [
    {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.9-flash-preview", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.8-flash-tts", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-9.0-flash", "supportedGenerationMethods": ["embedContent"]},
]}
OK_ANSWER = {"candidates": [{"content": {"parts": [{"text": "x", "thought": True}, {"text": '```json\n{"ok": true}\n```'}]}}]}


def gemini_server(behaviour):
    """behaviour: model -> 'ok' | 'timeout' | 503 | 404"""
    calls = []

    def handler(req: httpx.Request):
        assert req.headers["x-goog-api-key"] == "k"
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=MODELS)
        model = req.url.path.split("/models/")[1].split(":")[0]
        calls.append(model)
        b = behaviour.get(model, "ok")
        if b == "timeout":
            raise httpx.ReadTimeout("slow", request=req)
        if b != "ok":
            return httpx.Response(b, text=f"error {b}")
        return httpx.Response(200, json=OK_ANSWER)

    return client(handler), calls


def test_rank_models_prefers_flash_then_lite_and_skips_previews():
    from app.services.gemini import rank_models

    names = {m["name"] for m in MODELS["models"] if "generateContent" in m["supportedGenerationMethods"]}
    assert rank_models(names) == ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-flash-latest"]


def test_picks_best_model_that_actually_answers():
    c, _ = gemini_server({"gemini-3.8-flash": "timeout", "gemini-2.5-flash": 404})
    g = Gemini(api_key="k", client=c, cache_file=None)
    assert g.resolve_model() == "gemini-3.5-flash-lite"
    assert g.generate_json("hi", {"type": "OBJECT"}) == {"ok": True}


def test_falls_through_to_next_model_when_chosen_one_fails_later(tmp_path):
    behaviour = {}
    c, calls = gemini_server(behaviour)
    g = Gemini(api_key="k", client=c, cache_file=None)
    assert g.resolve_model() == "gemini-3.8-flash"
    behaviour["gemini-3.8-flash"] = 503  # becomes overloaded after the probe
    calls.clear()
    assert g.generate_json("hi", {}) == {"ok": True}
    assert calls[0] == "gemini-3.8-flash" and calls[-1] != "gemini-3.8-flash"
    assert g.model_in_use != "gemini-3.8-flash"


def test_model_choice_is_cached_per_key(tmp_path):
    cache = tmp_path / "g.json"
    c, calls = gemini_server({"gemini-3.8-flash": 503})
    Gemini(api_key="k", client=c, cache_file=cache).resolve_model()
    probes = len(calls)
    assert Gemini(api_key="k", client=c, cache_file=cache).resolve_model() == "gemini-2.5-flash"
    assert len(calls) == probes  # second instance used the cache, no new probes
    assert "k" not in cache.read_text().split('"key"')[0]  # the key itself is not stored


def test_preferred_model_is_tried_first():
    c, _ = gemini_server({})
    assert Gemini(api_key="k", model="gemini-3.5-flash-lite", client=c, cache_file=None).resolve_model() == "gemini-3.5-flash-lite"


def test_no_working_model_is_a_clear_error():
    c, _ = gemini_server({m: 503 for m in ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-3.5-flash-lite",
                                           "gemini-flash-latest"]})
    with pytest.raises(ServiceError, match="no model answered"):
        Gemini(api_key="k", client=c, cache_file=None).resolve_model()


def test_gemini_error_never_contains_the_key():
    g = Gemini(api_key="secret-key-123", model="m", client=client(lambda r: httpx.Response(400, text="bad")),
               cache_file=None)
    g._working = ["m"]
    with pytest.raises(ServiceError) as e:
        g.generate_json("x", {})
    assert "secret-key-123" not in str(e.value)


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
