"""Interactive helper used by setup scripts: create .env and ask for missing API keys.

Usage:  python -m app.setup_keys [--no-prompt]
Press Enter to skip any key; you can add it later by editing .env.
"""

from __future__ import annotations

import shutil
import sys

from app.config import ENV_FILE, ROOT

KEYS = {
    "GEMINI_API_KEY": "Gemini API key (https://aistudio.google.com/apikey)",
    "PEXELS_API_KEY": "Pexels API key (https://www.pexels.com/api/)",
    "PIXABAY_API_KEY": "Pixabay API key (https://pixabay.com/api/docs/)",
}


def _read() -> list[str]:
    return ENV_FILE.read_text(encoding="utf-8").splitlines()


def _value(lines: list[str], key: str) -> str:
    for line in lines:
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return ""


def _set(lines: list[str], key: str, value: str) -> list[str]:
    for i, line in enumerate(lines):
        if line.startswith(f"{key}="):
            lines[i] = f"{key}={value}"
            return lines
    return [*lines, f"{key}={value}"]


def main() -> None:
    if not ENV_FILE.exists():
        shutil.copy(ROOT / ".env.example", ENV_FILE)
        print(f"Created {ENV_FILE}")

    if "--no-prompt" in sys.argv or not sys.stdin.isatty():
        return

    lines = _read()
    missing = [k for k in KEYS if not _value(lines, k)]
    if not missing:
        return
    print("\nAPI keys are free and only needed from Phase 3. Press Enter to skip any of them.")
    for key in missing:
        value = input(f"  {KEYS[key]}: ").strip()
        if value:
            lines = _set(lines, key, value)
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
