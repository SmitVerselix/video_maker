"""Phase 1 check: render Hindi with Pillow's basic layout vs our HarfBuzz renderer.

Usage:  python scripts/check_hindi_text.py
Writes: output/checks/hindi_text.png
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont, features  # noqa: E402

from app.render.text import DEFAULT_FONT, draw_text  # noqa: E402

SAMPLES = [
    "MrBeast इतना बड़ा YouTuber कैसे बना?",
    "क्षत्रिय त्रिशूल श्रीमान स्क्रिप्ट",
    "कि की कु कृ र्म प्र द्ध ह्म ज्ञान",
    "सवाल ये है, क्या कोई record तोड़ पाएगा?",
    "Jimmy Donaldson जिन्हें दुनिया, MrBeast कि",  # Hindi after English (needs per-script shaping)
]


def main() -> Path:
    w, row, size = 1400, 110, 52
    img = Image.new("RGBA", (w, 120 + row * len(SAMPLES) * 2), "#0b0a10")
    d = ImageDraw.Draw(img)
    label = ImageFont.truetype(str(DEFAULT_FONT), 26)
    pil_font = ImageFont.truetype(str(DEFAULT_FONT), size, layout_engine=ImageFont.Layout.BASIC)
    d.text((30, 30), f"Pillow raqm available: {features.check('raqm')}", font=label, fill="#aaa")

    y = 120
    for s in SAMPLES:
        d.text((30, y), "Pillow basic:", font=label, fill="#f87171")
        d.text((260, y - 10), s, font=pil_font, fill="white")
        y += row
        d.text((30, y), "VOIDRUSH:", font=label, fill="#4ade80")
        draw_text(img, (260, y + 50), s, size, fill="white", stroke_width=4, stroke_fill="black")
        y += row

    out = ROOT / "output" / "checks" / "hindi_text.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    print(out)
    return out


if __name__ == "__main__":
    main()
