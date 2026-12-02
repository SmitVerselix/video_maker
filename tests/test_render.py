import subprocess

from PIL import Image

from app.media import ffmpeg_exe, media_duration
from app.render.background import Background, _radial_glow, composite_at
from app.render.writer import render_video


def test_background_frame_is_full_size_rgb():
    f = Background((1080, 1920)).frame(1.0)
    assert f.mode == "RGB" and f.size == (1080, 1920)


def test_glow_fades_to_zero_at_edges():
    glow = _radial_glow(200, (255, 0, 255, 200))
    alpha = glow.getchannel("A")
    assert max(alpha.getpixel((x, 0)) for x in range(200)) == 0
    assert alpha.getpixel((100, 100)) > 150


def test_composite_at_handles_negative_and_overflowing_positions():
    dst = Image.new("RGBA", (50, 50))
    src = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    composite_at(dst, src, -20, 30)
    assert dst.getpixel((0, 49)) == (255, 0, 0, 255)
    assert dst.getpixel((25, 49)) == (0, 0, 0, 0)
    composite_at(dst, src, 100, 100)  # fully outside: no error


def test_render_video_with_audio(tmp_path):
    tone = tmp_path / "tone.wav"
    subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=2", str(tone)], check=True)
    seen = []
    out = render_video(tmp_path / "v.mp4", (64, 112), 10, 1.5,
                       lambda t: Image.new("RGB", (64, 112), (int(t * 100), 0, 0)),
                       audio_path=tone, progress=seen.append)
    assert abs(media_duration(out) - 1.5) < 0.15
    info = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(out)], capture_output=True, text=True).stderr
    assert "Video: h264" in info and "Audio: aac" in info
    assert seen[-1] == 1.0
