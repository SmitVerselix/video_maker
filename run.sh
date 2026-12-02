#!/usr/bin/env bash
# Start VOIDRUSH Video Maker and open it in the browser.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Not set up yet. Run ./setup.sh first."
  exit 1
fi
exec .venv/bin/python -m app
