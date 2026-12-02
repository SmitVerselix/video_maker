"""Phase 1 check: Edge TTS Hindi voiceover returns word-level timestamps.

Usage:  python scripts/check_tts.py [voice]
Writes: output/checks/tts_<voice>.mp3 and tts_<voice>.json
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.media import media_duration  # noqa: E402
from app.pipeline.tts import DEFAULT_VOICE, synthesize  # noqa: E402

SCRIPT = (
    "Jimmy Donaldson, जिन्हें दुनिया MrBeast के नाम से जानती है। "
    "उनकी कहानी सिर्फ महंगे challenges की नहीं है। "
    "सवाल ये है, क्या कोई दूसरा creator उनका record तोड़ पाएगा?"
)


def main() -> None:
    voice = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_VOICE
    out = ROOT / "output" / "checks" / f"tts_{voice}.mp3"
    words = synthesize(SCRIPT, out, voice)
    duration = media_duration(out)
    out.with_suffix(".json").write_text(json.dumps([w.to_dict() for w in words], ensure_ascii=False, indent=2))

    for w in words:
        print(f"{w.start:6.2f} – {w.end:6.2f}  {w.text}")
    print(f"\nvoice={voice} words={len(words)} audio={duration:.2f}s last_word_end={words[-1].end if words else 0:.2f}s")
    print(out)
    if not words:
        sys.exit("FAIL: no word timestamps returned")
    if words[-1].end > duration + 0.5:
        sys.exit("FAIL: word timings run past the end of the audio")
    print("PASS")


if __name__ == "__main__":
    main()
