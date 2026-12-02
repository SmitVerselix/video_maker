"""Settings loaded from ``.env`` (see ``.env.example``)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
OUTPUT_DIR = ROOT / "output"
DATA_DIR = ROOT / "data"
ASSETS_DIR = ROOT / "assets"


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    gemini_model: str
    pexels_api_key: str
    pixabay_api_key: str
    default_voice: str
    host: str
    port: int
    ffmpeg_binary: str


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_dotenv(ENV_FILE, override=False)  # real environment variables win over .env
    return Settings(
        gemini_api_key=_env("GEMINI_API_KEY"),
        gemini_model=_env("GEMINI_MODEL"),
        pexels_api_key=_env("PEXELS_API_KEY"),
        pixabay_api_key=_env("PIXABAY_API_KEY"),
        default_voice=_env("DEFAULT_VOICE", "hi-IN-MadhurNeural"),
        host=_env("HOST", "127.0.0.1"),
        port=int(_env("PORT", "8000")),
        ffmpeg_binary=_env("FFMPEG_BINARY"),
    )
