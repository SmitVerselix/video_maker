"""Health checks: is this machine ready to make videos?

Usage:
    python -m app.doctor            # offline checks
    python -m app.doctor --online   # also test Edge TTS over the network
Exit code is 1 if any required check fails.
"""

from __future__ import annotations

import platform
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.config import ENV_FILE, get_settings
from app.render.text import DEFAULT_FONT


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def _python() -> Check:
    ok = sys.version_info >= (3, 11)
    return Check("Python 3.11+", ok, f"{platform.python_version()} ({sys.executable})")


def _ffmpeg() -> Check:
    try:
        from app.media import ffmpeg_exe, ffmpeg_version

        return Check("FFmpeg", True, f"{ffmpeg_version()} → {ffmpeg_exe()}")
    except Exception as e:  # noqa: BLE001 - report anything as a failed check
        return Check("FFmpeg", False, str(e))


def _fonts() -> Check:
    ok = Path(DEFAULT_FONT).is_file()
    return Check("Fonts", ok, str(DEFAULT_FONT) if ok else f"missing {DEFAULT_FONT}")


def _hindi_shaping() -> Check:
    try:
        from app.render.text import render_line, shape_glyph_ids

        conjunct = len(shape_glyph_ids("क्ष")) == 1  # क + ् + ष → one ligature glyph
        reorder = shape_glyph_ids("कि")[0] != shape_glyph_ids("क")[0]  # ि drawn before क
        rendered = render_line("नमस्ते VOIDRUSH", 48).mask.getbbox() is not None
        ok = conjunct and reorder and rendered
        return Check("Hindi text shaping", ok, f"conjuncts={conjunct} matra_reorder={reorder} render={rendered}")
    except Exception as e:  # noqa: BLE001
        return Check("Hindi text shaping", False, str(e))


def _env_file() -> Check:
    return Check(".env file", ENV_FILE.is_file(), str(ENV_FILE) if ENV_FILE.is_file() else "missing (run setup)", required=False)


def _api_keys() -> list[Check]:
    s = get_settings()
    keys = {"Gemini API key": s.gemini_api_key, "Pexels API key": s.pexels_api_key, "Pixabay API key": s.pixabay_api_key}
    return [Check(n, bool(v), "set" if v else "not set (needed from Phase 3)", required=False) for n, v in keys.items()]


def _edge_tts() -> Check:
    try:
        from app.pipeline.tts import synthesize

        with tempfile.TemporaryDirectory() as tmp:
            words = synthesize("नमस्ते, VOIDRUSH में आपका स्वागत है।", Path(tmp) / "t.mp3", get_settings().default_voice)
        return Check("Edge TTS (online)", bool(words), f"{len(words)} word timings")
    except Exception as e:  # noqa: BLE001
        return Check("Edge TTS (online)", False, f"{type(e).__name__}: {e}")


def run_checks(online: bool = False) -> list[Check]:
    checks = [_python(), _ffmpeg(), _fonts(), _hindi_shaping(), _env_file(), *_api_keys()]
    if online:
        checks.append(_edge_tts())
    return checks


def main() -> int:
    checks = run_checks(online="--online" in sys.argv)
    for c in checks:
        mark = "OK  " if c.ok else ("FAIL" if c.required else "WARN")
        print(f"[{mark}] {c.name:<22} {c.detail}")
    failed = [c for c in checks if c.required and not c.ok]
    print("\nAll required checks passed." if not failed else f"\n{len(failed)} required check(s) failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
