"""Settings from ``.env`` (see ``.env.example``), editable from the dashboard's Settings page.

Values set in the real environment (e.g. ``export GEMINI_API_KEY=...``) win over
``.env``. ``.env`` is re-read by ``reload_settings()``, so dashboard changes apply
without restarting the app.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
OUTPUT_DIR = ROOT / "output"
DATA_DIR = ROOT / "data"
ASSETS_DIR = ROOT / "assets"

# The process environment as it was at start-up, before anything read .env.
_PROCESS_ENV = {k: v for k, v in os.environ.items() if v}


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    gemini_model: str
    pexels_api_key: str
    pixabay_api_key: str
    pollinations_api_key: str
    ai_images_per_video: int
    render_workers: int  # 0 = automatic
    voice_speed: int  # percent faster than Edge TTS's default pace
    default_voice: str
    default_caption_script: str
    default_post_language: str
    host: str
    port: int
    ffmpeg_binary: str


def env_file_values() -> dict[str, str]:
    if not ENV_FILE.exists():
        return {}
    return {k: (v or "").strip() for k, v in dotenv_values(ENV_FILE).items()}


def set_in_process_env(name: str) -> bool:
    """True if ``name`` comes from the real environment, which overrides .env."""
    return bool(_PROCESS_ENV.get(name, "").strip())


def _int(value: str, default: int) -> int:
    try:
        return int(value)
    except ValueError:
        return default


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    values = {**env_file_values(), **_PROCESS_ENV}

    def env(name: str, default: str = "") -> str:
        return (values.get(name) or default).strip()

    pollinations = env("POLLINATIONS_API_KEY")
    return Settings(
        gemini_api_key=env("GEMINI_API_KEY"),
        gemini_model=env("GEMINI_MODEL"),
        pexels_api_key=env("PEXELS_API_KEY"),
        pixabay_api_key=env("PIXABAY_API_KEY"),
        pollinations_api_key=pollinations,
        # AI images are off by default (free keyless Pollinations allows only ~1 image / 45 s).
        ai_images_per_video=_int(env("AI_IMAGES_PER_VIDEO"), 8 if pollinations else 0),
        render_workers=_int(env("RENDER_WORKERS"), 0),
        voice_speed=_int(env("VOICE_SPEED"), 15),
        default_voice=env("DEFAULT_VOICE", "hi-IN-MadhurNeural"),
        default_caption_script=env("DEFAULT_CAPTION_SCRIPT", "devanagari"),
        default_post_language=env("DEFAULT_POST_LANGUAGE", "hinglish"),
        host=env("HOST", "127.0.0.1"),
        port=_int(env("PORT"), 8000),
        ffmpeg_binary=env("FFMPEG_BINARY"),
    )


def reload_settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()
