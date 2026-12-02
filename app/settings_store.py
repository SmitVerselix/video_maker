"""Editable settings: field definitions, validation and safe writes to ``.env``.

Used by the dashboard Settings page and by ``python -m app.setup_keys``.
Secret values are never sent back to the browser, only "set, ends with …abcd".
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field

from app import config
from app.pipeline.tts import VOICES


@dataclass(frozen=True)
class SettingField:
    name: str
    label: str
    kind: str  # "secret" | "text" | "number" | "select"
    help: str = ""
    link: str = ""
    placeholder: str = ""
    options: dict[str, str] = field(default_factory=dict)
    pattern: str = ""  # allowed characters for text/secret values


# API keys come in several formats (e.g. Google's "AIza…" and newer "AQ.…" keys), so allow
# any printable characters except whitespace, quotes and "#" (which would break the .env line).
_KEY_PATTERN = r"[^\s\"'#=]{10,300}"

FIELDS: list[SettingField] = [
    SettingField("GEMINI_API_KEY", "Gemini API key", "secret",
                 "Plans the visuals and motion graphics, writes Hinglish captions (and titles/descriptions in Phase 5).",
                 "https://aistudio.google.com/apikey", pattern=_KEY_PATTERN),
    SettingField("PEXELS_API_KEY", "Pexels API key (optional)", "secret",
                 "Stock video. Pexels has paused new keys; add one only if you already have it.",
                 "https://www.pexels.com/api/", pattern=_KEY_PATTERN),
    SettingField("PIXABAY_API_KEY", "Pixabay API key (optional)", "secret",
                 "Stock video. Optional: free photos and motion graphics work without it.",
                 "https://pixabay.com/api/docs/", pattern=_KEY_PATTERN),
    SettingField("POLLINATIONS_API_KEY", "Pollinations API key (optional)", "secret",
                 "Only needed for AI images. Without it, AI images are limited to 1 every ~45 s.",
                 "https://enter.pollinations.ai", pattern=_KEY_PATTERN),
    SettingField("GEMINI_MODEL", "Gemini model", "text",
                 "Leave blank to use the best model that is answering right now (checked automatically).",
                 placeholder="automatic", pattern=r"[A-Za-z0-9._\-]{0,80}"),
    SettingField("AI_IMAGES_PER_VIDEO", "AI images per video", "number",
                 "0 or blank = off (default without a Pollinations key). Without a key keep it at 2 or less.", placeholder="automatic"),
    SettingField("RENDER_WORKERS", "Render speed (parallel workers)", "number",
                 "How many CPU cores render at once. Blank = automatic (about one per core, max 6). "
                 "Use 1 if the computer gets too hot or slow while rendering.", placeholder="automatic"),
    SettingField("DEFAULT_VOICE", "Default voice", "select", "Can still be changed per video.",
                 options=VOICES),
    SettingField("VOICE_SPEED", "Voice speed", "select",
                 "How fast the narrator speaks. Long pauses between sentences are always shortened. "
                 "Can still be changed per video.",
                 options={"0": "Normal (Edge default)", "15": "Natural (+15%, recommended)", "25": "Fast (+25%)"}),
    SettingField("DEFAULT_CAPTION_SCRIPT", "Default caption style", "select", "Can still be changed per video.",
                 options={"devanagari": "As written (Hindi in Devanagari)", "roman": "Roman Hinglish (kaise bana?)"}),
    SettingField("DEFAULT_POST_LANGUAGE", "Default title & description language", "select",
                 "Can still be changed per video.",
                 options={"hinglish": "Hinglish (Roman)", "hindi": "Hindi (Devanagari) + English",
                          "mixed": "Mixed: Hinglish + an English line"}),
]
BY_NAME = {f.name: f for f in FIELDS}


class SettingsError(ValueError):
    """A submitted value is invalid. The message is safe to show (never contains a key)."""


def mask(value: str) -> str:
    return f"set, ends with …{value[-4:]}" if len(value) >= 8 else "set"


def describe() -> list[dict]:
    """Current state of each field for the Settings page (secrets masked)."""
    file_values = config.env_file_values()
    s = config.get_settings()
    effective = {
        "GEMINI_API_KEY": s.gemini_api_key, "PEXELS_API_KEY": s.pexels_api_key,
        "PIXABAY_API_KEY": s.pixabay_api_key, "POLLINATIONS_API_KEY": s.pollinations_api_key,
        "GEMINI_MODEL": s.gemini_model, "DEFAULT_VOICE": s.default_voice,
        "DEFAULT_CAPTION_SCRIPT": s.default_caption_script, "DEFAULT_POST_LANGUAGE": s.default_post_language,
        "AI_IMAGES_PER_VIDEO": file_values.get("AI_IMAGES_PER_VIDEO", ""),
        "RENDER_WORKERS": file_values.get("RENDER_WORKERS", ""),
        "VOICE_SPEED": str(s.voice_speed),
    }
    out = []
    for f in FIELDS:
        value = effective.get(f.name, "")
        out.append({
            "name": f.name, "label": f.label, "kind": f.kind, "help": f.help, "link": f.link,
            "placeholder": f.placeholder, "options": f.options,
            "is_set": bool(value),
            "display": mask(value) if f.kind == "secret" and value else ("" if f.kind == "secret" else value),
            "from_environment": config.set_in_process_env(f.name),
        })
    return out


def validate(name: str, value: str) -> str:
    f = BY_NAME.get(name)
    if f is None:
        raise SettingsError(f"Unknown setting {name!r}")
    value = value.strip()
    if any(c in value for c in "\r\n\0"):
        raise SettingsError(f"{f.label}: must be a single line")
    if value == "":
        return value
    if f.kind == "number":
        if not value.isdigit() or not 0 <= int(value) <= 30:
            raise SettingsError(f"{f.label}: enter a whole number from 0 to 30")
    elif f.kind == "select":
        if value not in f.options:
            raise SettingsError(f"{f.label}: choose one of the listed options")
    elif f.pattern and not re.fullmatch(f.pattern, value):
        what = "key" if f.kind == "secret" else "value"
        raise SettingsError(f"{f.label}: that doesn't look like a valid {what} (check for spaces or missing characters)")
    return value


# ---------- .env file editing ----------

def _line_key(line: str) -> str | None:
    m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
    return m.group(1) if m else None


def ensure_env_file() -> bool:
    """Create .env from .env.example if missing. Returns True if it was created."""
    if config.ENV_FILE.exists():
        return False
    example = config.ROOT / ".env.example"
    if example.exists():
        shutil.copy(example, config.ENV_FILE)
    else:
        config.ENV_FILE.write_text("", encoding="utf-8")
    _restrict(config.ENV_FILE)
    return True


def write_values(values: dict[str, str]) -> None:
    """Set ``NAME=value`` lines in .env, keeping comments and other lines. Written atomically."""
    ensure_env_file()
    lines = config.ENV_FILE.read_text(encoding="utf-8").splitlines()
    remaining = dict(values)
    for i, line in enumerate(lines):
        key = _line_key(line)
        if key in remaining:
            lines[i] = f"{key}={remaining.pop(key)}"
    lines += [f"{k}={v}" for k, v in remaining.items()]

    fd, tmp = tempfile.mkstemp(dir=config.ENV_FILE.parent, prefix=".env.", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        _restrict(tmp)
        os.replace(tmp, config.ENV_FILE)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _restrict(path) -> None:
    """Owner-only read/write on macOS/Linux (no-op on Windows)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def save(updates: dict[str, str], clear: list[str] | None = None) -> list[str]:
    """Validate and save. For secrets an empty value means "keep the current key".
    Returns the names that changed. Raises SettingsError on the first invalid value."""
    clear = clear or []
    to_write: dict[str, str] = {}
    for name, raw in updates.items():
        f = BY_NAME.get(name)
        if f is None:
            raise SettingsError(f"Unknown setting {name!r}")
        value = validate(name, raw)
        if f.kind == "secret" and value == "":
            continue  # blank secret field = unchanged
        to_write[name] = value
    for name in clear:
        if name not in BY_NAME:
            raise SettingsError(f"Unknown setting {name!r}")
        to_write[name] = ""
    current = config.env_file_values()
    changed = [k for k, v in to_write.items() if current.get(k, "") != v]
    if changed:
        write_values({k: to_write[k] for k in changed})
    config.reload_settings()
    return changed
