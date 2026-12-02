#!/usr/bin/env bash
# VOIDRUSH Video Maker setup for macOS / Linux.
# Creates .venv, installs Python packages (FFmpeg + Hindi text shaping come via pip),
# creates .env, and runs the health check.
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for cand in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$cand" >/dev/null 2>&1 &&
     "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$cand"
    break
  fi
done

if [ -z "$PY" ]; then
  echo "Python 3.11 or newer was not found."
  echo "  macOS:          brew install python@3.12   (or download from https://www.python.org/downloads/)"
  echo "  Ubuntu/Debian:  sudo apt install python3.12 python3.12-venv"
  echo "  Fedora:         sudo dnf install python3.12"
  exit 1
fi
echo "==> Using $("$PY" --version) at $(command -v "$PY")"

if [ ! -x .venv/bin/python ]; then
  echo "==> Creating virtual environment (.venv)"
  if ! "$PY" -m venv .venv; then
    echo "Could not create a virtual environment. On Ubuntu/Debian install the venv package, e.g.:"
    echo "  sudo apt install python3-venv"
    exit 1
  fi
fi

echo "==> Installing Python packages (first run takes a minute)"
.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install -r requirements.txt --quiet

echo "==> Configuring .env"
.venv/bin/python -m app.setup_keys

echo "==> Health check"
.venv/bin/python -m app.doctor

echo
echo "Setup complete. Start the app with:  ./run.sh"
