"""Used by the setup scripts: create .env and optionally ask for missing API keys.

Usage:  python -m app.setup_keys [--no-prompt]
Press Enter to skip any key. You can add or change keys any time on the
dashboard's Settings page (http://127.0.0.1:8000/settings).
"""

from __future__ import annotations

import sys

from app import config
from app.settings_store import BY_NAME, SettingsError, ensure_env_file, save

ASK = ["GEMINI_API_KEY"]  # stock keys are optional; add them on the Settings page


def main() -> None:
    if ensure_env_file():
        print(f"Created {config.ENV_FILE}")

    if "--no-prompt" in sys.argv or not sys.stdin.isatty():
        return

    current = config.env_file_values()
    missing = [k for k in ASK if not current.get(k)]
    if not missing:
        return
    print("\nPaste your free API keys, or press Enter to skip.")
    print("You can also add or change them later on the Settings page of the app.")
    for name in missing:
        f = BY_NAME[name]
        while True:
            value = input(f"  {f.label} ({f.link}): ").strip()
            try:
                save({name: value})
                break
            except SettingsError as e:
                print(f"    {e}")


if __name__ == "__main__":
    main()
