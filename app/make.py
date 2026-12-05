"""Make a Short from the command line.

Usage:
    python -m app.make --file script.txt [--voice hi-IN-SwaraNeural]
    python -m app.make "MrBeast इतना बड़ा YouTuber कैसे बना? ..."
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.config import get_settings
from app.pipeline.short import VideoOptions, make_short
from app.pipeline.tts import VOICES


def main() -> int:
    ap = argparse.ArgumentParser(description="Script → VOIDRUSH Short (1080×1920 MP4)")
    ap.add_argument("script", nargs="?", help="voiceover text (or use --file)")
    ap.add_argument("--file", type=Path, help="read the voiceover text from this file")
    ap.add_argument("--voice", choices=list(VOICES), help="Edge TTS voice (default from .env)")
    ap.add_argument("--out", type=Path, help="output folder (default output/videos/<timestamp>)")
    ap.add_argument("--captions", choices=["devanagari", "roman"],
                    help="caption script: as written (devanagari) or Roman Hinglish (default from Settings)")
    ap.add_argument("--media", type=Path, nargs="*", default=[],
                    help="your own images/clips; each is placed in the scene it fits best")
    ap.add_argument("--speed", type=int, metavar="PERCENT",
                    help="voice speed: 0 = Edge default, 15 = natural (default from Settings), 25 = fast")
    ap.add_argument("--format", choices=["short", "long"], default="short",
                    help="short = 1080×1920 YouTube Short; long = 1920×1080 video with subtitles + .srt")
    ap.add_argument("--style", choices=["cinematic", "stickman"], default="cinematic",
                    help="cinematic = photos + motion graphics; stickman = every scene an animated stick-figure "
                         "cartoon drawn in code")
    ap.add_argument("--post-language", choices=["hinglish", "hindi", "mixed"],
                    help="language of the title/description/etc. (default from theme.json)")
    for flag, what in (("intro", "1 s logo intro"), ("outro", "follow end card"), ("music", "background music"),
                       ("sfx", "sound effects"), ("watermark", "corner logo"), ("progress", "progress bar")):
        ap.add_argument(f"--no-{flag}", action="store_true", help=f"leave out the {what}")
    args = ap.parse_args()
    if args.style == "stickman" and args.media:
        ap.error("--media can't be used with --style stickman (every scene is a drawing)")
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

    options = VideoOptions.from_theme(
        intro=False if args.no_intro else None, outro=False if args.no_outro else None,
        music=False if args.no_music else None, sfx=False if args.no_sfx else None,
        watermark=False if args.no_watermark else None, progress_bar=False if args.no_progress else None)
    result = make_short(text, voice=args.voice, out_dir=args.out, on_stage=on_stage,
                        caption_script=args.captions or get_settings().default_caption_script,
                        uploads=args.media, options=options,
                        post_language=args.post_language, video_format=args.format, voice_speed=args.speed,
                        visual_style=args.style)
    sources: dict[str, int] = {}
    for a in result.assets:
        sources[a.source] = sources.get(a.source, 0) + 1
    print(f"\n\nVideo:    {result.video}")
    print(f"Length:   {result.duration:.1f}s · {len(result.words)} words · {len(result.assets)} scenes")
    print("Visuals:  " + ", ".join(f"{n} {s}" for s, n in sorted(sources.items())))
    print(f"Took:     {result.render_seconds:.0f}s")
    if result.posting:
        print(f"Title:    {result.posting.titles[0] if result.posting.titles else '-'}")
        print(f"Posting:  {result.folder / 'posting.md'}  (titles, description, tags, comment, Instagram)")
        print(f"Thumb:    {result.thumbnail}")
    for w in result.warnings:
        print(f"WARNING:  {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
