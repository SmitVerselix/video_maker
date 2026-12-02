"""Render one frame of every motion-graphic template into a contact sheet.

Usage:  python scripts/preview_graphics.py
Writes: output/checks/graphics.png
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from app.render.background import MotionBackdrop  # noqa: E402
from app.render.graphics import GraphicSpec, make_card  # noqa: E402

SPECS = [
    GraphicSpec("headline", headline="असली कहानी", icon="auto_awesome"),
    GraphicSpec("stat", number="300M+", label="subscribers", icon="groups"),
    GraphicSpec("question", headline="क्या कोई record तोड़ पाएगा?"),
    GraphicSpec("list", headline="3 बड़े राज़", items=["बड़े challenges", "Storytelling", "हर video बेहतर"]),
    GraphicSpec("versus", headline="कौन जीतेगा?", left="MrBeast", right="PewDiePie"),
    GraphicSpec("timeline", headline="Journey", items=["2012: पहला video", "2017: Viral", "2024: Global brand"]),
    GraphicSpec("kinetic", headline="हर video पहले से बड़ा"),
]


def main() -> Path:
    size = (1080, 1920)
    backdrop = MotionBackdrop(size)
    thumbs = []
    for spec in SPECS:
        card = make_card(spec, size, backdrop, duration=4.0)
        thumbs.append(card.frame(3.6).resize((270, 480)))
    sheet = Image.new("RGB", (270 * len(thumbs), 480))
    for i, th in enumerate(thumbs):
        sheet.paste(th, (i * 270, 0))
    out = ROOT / "output" / "checks" / "graphics.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    print(out)
    return out


if __name__ == "__main__":
    main()
