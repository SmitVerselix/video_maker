# VOIDRUSH Video Maker

Paste a Hindi voiceover script → get a finished YouTube Short (or long video) plus the title, description, hashtags, tags, pinned comment, thumbnail and Instagram caption to post it with. Runs locally, free services only. See [PLAN.md](PLAN.md) for the full design.

**Status:** Phases 1–2 done. A script becomes a 1080×1920 Short with Hindi voiceover and word-by-word highlighted captions on an animated VOIDRUSH background. Stock footage and AI visuals come in Phase 3, and the browser Generate page in Phase 6.

## Make a Short (command line, until the web page arrives)

```bash
.venv/bin/python -m app.make --file samples/day01_mrbeast.txt
.venv/bin/python -m app.make "MrBeast इतना बड़ा YouTuber कैसे बना? ..." --voice hi-IN-SwaraNeural
```

The video and its working files (voice, word timings, captions) go to `output/videos/<timestamp>/`.

## Install

You need **Python 3.11+** and an internet connection. Nothing else: FFmpeg and the Hindi text libraries come with the Python packages.

**macOS / Linux**
```bash
git clone <repo-url> video_maker && cd video_maker
./setup.sh
./run.sh            # opens http://127.0.0.1:8000
```

**Windows**
```powershell
git clone <repo-url> video_maker; cd video_maker
.\setup.ps1         # or double-click setup.bat
.\run.ps1           # or double-click run.bat
```

Setup creates `.venv`, installs packages, creates `.env` (asks for API keys; press Enter to skip, since they're only needed from Phase 3) and runs the health check.

## Useful commands

| Command | What it does |
|---|---|
| `.venv/bin/python -m app.doctor` | Check this machine is ready (`--online` also tests the Hindi voice) |
| `.venv/bin/python scripts/check_hindi_text.py` | Writes `output/checks/hindi_text.png`, comparing broken vs correct Hindi rendering |
| `.venv/bin/python scripts/check_tts.py [voice]` | Generates a Hindi voiceover and prints each word's timing |
| `.venv/bin/python -m pytest` | Offline tests |
| `.venv/bin/python -m pytest -m online -o addopts=""` | Tests that call Edge TTS |

On Windows use `.venv\Scripts\python.exe` instead of `.venv/bin/python`.

## API keys (free, from Phase 3)

| Key | Get it at |
|---|---|
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey |
| `PEXELS_API_KEY` | https://www.pexels.com/api/ |
| `PIXABAY_API_KEY` | https://pixabay.com/api/docs/ |

Keys live in `.env`, which is git-ignored and never committed.

## Fonts

`assets/fonts/` bundles **Poppins** (Latin + Devanagari) under the SIL Open Font License ([OFL-Poppins.txt](assets/fonts/OFL-Poppins.txt)).
