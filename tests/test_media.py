import subprocess

from app.media import ffmpeg_exe, media_duration


def test_ffmpeg_runs():
    out = subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, text=True, check=True)
    assert out.stdout.startswith("ffmpeg version")


def test_media_duration(tmp_path):
    wav = tmp_path / "tone.wav"
    subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1.5", str(wav)],
        check=True,
    )
    assert abs(media_duration(wav) - 1.5) < 0.05
