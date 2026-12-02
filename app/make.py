"""Make a Short from the command line.

Usage:
    python -m app.make --file script.txt [--voice hi-IN-SwaraNeural]
    python -m app.make "MrBeast इतना बड़ा YouTuber कैसे बना? ..."
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.pipeline.short import make_short
from app.pipeline.tts import VOICES


def main() -> int:
    ap = argparse.ArgumentParser(description="Script → VOIDRUSH Short (1080×1920 MP4)")
    ap.add_argument("script", nargs="?", help="voiceover text (or use --file)")
    ap.add_argument("--file", type=Path, help="read the voiceover text from this file")
    ap.add_argument("--voice", choices=list(VOICES), help="Edge TTS voice (default from .env)")
    ap.add_argument("--out", type=Path, help="output folder (default output/videos/<timestamp>)")
    ap.add_argument("--captions", choices=["devanagari", "roman"], default="devanagari",
                    help="caption script: as written (devanagari) or Roman Hinglish")
    ap.add_argument("--media", type=Path, nargs="*", default=[],
                    help="your own images/clips; each is placed in the scene it fits best")
    args = ap.parse_args()
    for m in args.media:
        if not m.is_file():
            ap.error(f"media file not found: {m}")

    if args.file:
        text = args.file.read_text(encoding="utf-8")
    elif args.script:
        text = args.script
    else:
        ap.error("give the script text or --file")

    last = {"stage": None}

    def on_stage(name: str, p: float) -> None:
        if name != last["stage"]:
            print()
            last["stage"] = name
        print(f"\r  {name:<9} {p * 100:5.1f}%", end="", flush=True)

    result = make_short(text, voice=args.voice, out_dir=args.out, on_stage=on_stage,
                        caption_script=args.captions, uploads=args.media)
    sources: dict[str, int] = {}
    for a in result.assets:
        sources[a.source] = sources.get(a.source, 0) + 1
    print(f"\n\nVideo:    {result.video}")
    print(f"Length:   {result.duration:.1f}s · {len(result.words)} words · {len(result.assets)} scenes")
    print("Visuals:  " + ", ".join(f"{n} {s}" for s, n in sorted(sources.items())))
    print(f"Took:     {result.render_seconds:.0f}s")
    for w in result.warnings:
        print(f"WARNING:  {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
