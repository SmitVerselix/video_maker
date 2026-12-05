import subprocess

import numpy as np
import pytest

from app import config
from app.media import ffmpeg_exe, media_duration
from app.pipeline.align import CaptionWord
from app.pipeline.scenes import Scene
from app.pipeline.visuals import SceneAsset
from app.render import parallel
from app.render.graphics import GraphicSpec
from app.render.media_frames import ClipReader
from app.render.plan import Drawer, RenderPlan
from app.render.scene_track import SceneTrack


def test_segments_cover_all_frames_contiguously():
    segs = parallel._segments(total_frames=1800, fps=30, workers=4)
    assert len(segs) == 4 and segs[0][0] == 0 and segs[-1][1] == 1800
    assert all(segs[i][1] == segs[i + 1][0] for i in range(len(segs) - 1))
    assert parallel._segments(total_frames=90, fps=30, workers=4) == [(0, 90)]  # 3 s: not worth splitting


def test_auto_workers_uses_setting(monkeypatch):
    monkeypatch.setenv("RENDER_WORKERS", "3")
    monkeypatch.setattr(config, "_PROCESS_ENV", {"RENDER_WORKERS": "3"})
    config.reload_settings()
    try:
        assert parallel.auto_workers() == 3
    finally:
        monkeypatch.setattr(config, "_PROCESS_ENV", {})
        config.reload_settings()
    assert 1 <= parallel.auto_workers() <= 6


@pytest.fixture
def clip(tmp_path):
    out = tmp_path / "c.mp4"
    subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=3",
                    "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


def test_clip_reader_can_start_mid_clip(clip):
    full = ClipReader(clip, (64, 112), 10, 3.0)
    frames = [np.asarray(full.frame(i / 10), dtype=int) for i in range(12)]
    full.close()
    mid = ClipReader(clip, (64, 112), 10, 3.0, start_at=0.7)
    first = np.asarray(mid.frame(0), dtype=int)
    mid.close()
    diffs = [np.abs(first - f).mean() for f in frames]
    assert int(np.argmin(diffs)) == 7


def test_scene_track_can_seek_backwards(clip):
    scenes = [Scene(0, 0, 2, "a"), Scene(1, 2, 4, "b")]
    assets = [SceneAsset(0, "video", str(clip), GraphicSpec(headline="A"), "upload"),
              SceneAsset(1, "graphic", None, GraphicSpec(headline="B"), "graphic")]
    track = SceneTrack(scenes, assets, (1080, 1920), 10)
    a = track.frame(0.5)
    track.frame(3.0)
    again = track.frame(0.5)
    track.close()
    assert np.abs(np.asarray(a, dtype=int) - np.asarray(again, dtype=int)).mean() < 1.0


def _decode(path, t):
    raw = subprocess.run([ffmpeg_exe(), "-v", "error", "-ss", f"{t}", "-i", str(path), "-frames:v", "1",
                          "-vf", "scale=216:384", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).astype(int)


def test_parallel_render_matches_single_process(tmp_path, clip):
    scenes = [Scene(0, 0, 4, "a"), Scene(1, 4, 8, "b"), Scene(2, 8, 13, "c")]
    assets = [SceneAsset(0, "graphic", None, GraphicSpec("list", headline="तीन बातें", items=["एक", "दो", "तीन"]), "graphic"),
              SceneAsset(1, "video", str(clip), GraphicSpec(headline="B"), "upload"),
              SceneAsset(2, "graphic", None, GraphicSpec("stat", number="300M+", label="subscribers"), "graphic")]
    words = [CaptionWord(f"शब्द{i}", i * 0.5, i * 0.5 + 0.4, i % 4 == 3, i % 8 == 7) for i in range(24)]
    plan = RenderPlan(size=(1080, 1920), fps=10, intro_len=1.0, duration=13.0, outro_len=1.0, long_form=False,
                      scenes=scenes, assets=assets, caption_words=words)
    audio = tmp_path / "a.wav"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "sine=duration=15", "-ac", "2", str(audio)],
                   check=True)
    seen = []
    single = parallel.render_plan(plan, tmp_path / "single.mp4", audio, workers=1)
    multi = parallel.render_plan(plan, tmp_path / "multi.mp4", audio, progress=seen.append, workers=2)
    assert abs(media_duration(multi) - 15.0) < 0.15 and abs(media_duration(single) - 15.0) < 0.15
    assert seen and seen[-1] == 1.0 and seen == sorted(seen)
    assert not (tmp_path / ".segments").exists()
    for t in (0.5, 6.0, 7.5, 7.6, 12.0, 14.5):  # 7.5 s is the segment boundary; 6 s is inside the clip
        diff = np.abs(_decode(single, t) - _decode(multi, t)).mean()
        assert diff < 4.0, (t, diff)


def test_parallel_failure_falls_back_to_single_process(tmp_path, monkeypatch):
    calls = []

    def broken(*a, **k):
        raise RuntimeError("worker crashed")

    monkeypatch.setattr(parallel, "_render_parallel", broken)
    real = parallel.render_video
    monkeypatch.setattr(parallel, "render_video", lambda *a, **k: calls.append(1) or real(*a, **k))
    plan = RenderPlan(size=(1080, 1920), fps=5, intro_len=0.0, duration=14.0, outro_len=0.0, long_form=False,
                      scenes=[Scene(0, 0, 14, "x")], assets=[SceneAsset(0, "graphic", None, GraphicSpec(headline="X"), "graphic")],
                      caption_words=[], watermark=False, progress_bar=False)
    audio = tmp_path / "a.wav"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "sine=duration=14", str(audio)], check=True)
    out = parallel.render_plan(plan, tmp_path / "v.mp4", audio, workers=2)
    assert out.exists() and calls == [1]


def test_drawer_handles_intro_content_outro():
    plan = RenderPlan(size=(1920, 1080), fps=10, intro_len=1.0, duration=3.0, outro_len=2.0, long_form=True,
                      scenes=[Scene(0, 0, 3, "x")], assets=[SceneAsset(0, "graphic", None, GraphicSpec(headline="X"), "graphic")],
                      caption_words=[CaptionWord("नमस्ते", 0.2, 0.8, True, True)])
    d = Drawer(plan)
    frames = [d(t) for t in (0.3, 1.5, 4.5)]
    d.close()
    assert all(f.size == (1920, 1080) for f in frames) and len({f.tobytes() for f in frames}) == 3


def test_voice_retries_then_gives_a_clear_error(monkeypatch, tmp_path):
    from app.pipeline import tts

    calls = []

    async def flaky(text, out_path, voice, rate, pitch="+0Hz"):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("reset")
        return [tts.Word("नमस्ते", 0, 0.5)]

    monkeypatch.setattr(tts, "synthesize_async", flaky)
    monkeypatch.setattr(tts.time, "sleep", lambda s: None)
    assert tts.synthesize("x", tmp_path / "v.mp3")[0].text == "नमस्ते" and len(calls) == 3

    async def dead(*a):
        raise ConnectionError("offline")

    monkeypatch.setattr(tts, "synthesize_async", dead)
    with pytest.raises(tts.VoiceError, match="internet connection"):
        tts.synthesize("x", tmp_path / "v.mp3")


def test_disk_space_check(monkeypatch, tmp_path):
    import shutil
    from collections import namedtuple

    from app.pipeline import short

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(100e9, 99.5e9, 0.5e9))
    with pytest.raises(short.DiskSpaceError, match="0.5 GB free"):
        short.check_disk_space(tmp_path, "short")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(100e9, 98e9, 2e9))
    short.check_disk_space(tmp_path, "short")
    with pytest.raises(short.DiskSpaceError):
        short.check_disk_space(tmp_path, "long")


@pytest.mark.parametrize("exc,needle", [
    (OSError(28, "No space left on device"), "disk is full"),
    (RuntimeError("FFmpeg failed (1): boom"), "Encoding the video failed"),
    (MemoryError(), "ran out of memory"),
    (ValueError("The script is empty."), "The script is empty."),
])
def test_friendly_error_messages(exc, needle):
    from app.jobs import _friendly

    assert needle in _friendly(exc)


def test_gemini_retries_overload_on_same_model_but_moves_on_after_timeout(monkeypatch):
    import httpx

    from app.services import http as http_mod
    from app.services.gemini import Gemini

    monkeypatch.setattr(http_mod.time, "sleep", lambda s: None)
    calls = []
    answers = {"busy": iter([503, 200]), "slow": iter(["timeout"])}

    def handler(req):
        model = req.url.path.split("/models/")[1].split(":")[0]
        calls.append(model)
        a = next(answers[model], 200)
        if a == "timeout":
            raise httpx.ReadTimeout("slow", request=req)
        if a != 200:
            return httpx.Response(a, text="overloaded")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]})

    g = Gemini(api_key="k", client=httpx.Client(transport=httpx.MockTransport(handler)), cache_file=None)
    g._working = ["busy"]
    assert g.generate_json("x", {}) == {"ok": True} and calls == ["busy", "busy"]  # 503 retried on the same model
    calls.clear()
    g._working = ["slow", "busy"]
    assert g.generate_json("x", {}) == {"ok": True} and calls == ["slow", "busy"]  # timeout → next model, no retry


def test_regenerate_posting_kit_api(tmp_path, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from app import config, jobs, library
    from app.main import app
    from app.services.gemini import Gemini

    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(jobs, "submit", lambda vid: None)
    monkeypatch.setattr(Gemini, "from_settings", classmethod(lambda cls: None))  # offline kit
    vid = "20261202-150000-abcd"
    folder = library.videos_dir() / vid
    folder.mkdir(parents=True)
    (folder / "script.txt").write_text("MrBeast इतना बड़ा YouTuber कैसे बना? सवाल ये है।", encoding="utf-8")
    (folder / "meta.json").write_text(json.dumps({"format": "short", "post_language": "hinglish", "duration": 30,
                                                  "options": {"intro": True}}))
    scene = {"id": 0, "start": 0.0, "end": 30.0, "text": "MrBeast"}
    graphic = GraphicSpec(headline="MrBeast").to_dict()
    (folder / "scenes.json").write_text(json.dumps([{
        "scene": scene,
        "plan": {"scene_id": 0, "visual": "graphic", "search_query": "q", "image_prompt": "p", "graphic": graphic,
                 "upload": None, "source": "offline"},
        "asset": {"scene_id": 0, "kind": "graphic", "path": None, "graphic": graphic, "source": "graphic",
                  "credit": "", "note": ""}}]))
    (folder / "video.mp4").write_bytes(b"x")
    library.create(vid, status="done")
    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        r = c.post(f"/api/videos/{vid}/posting", headers={"X-Voidrush": "1"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["posting"]["titles"] and body["posting_source"] == "offline"
        assert (folder / "thumbnail.jpg").exists() and (folder / "posting.md").exists()
        assert library.get(vid).title == body["posting"]["titles"][0]
        assert c.post(f"/api/videos/{vid}/posting").status_code == 415  # needs our header
