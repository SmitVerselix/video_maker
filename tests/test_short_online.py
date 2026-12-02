import json

import pytest

from app.media import media_duration
from app.pipeline.short import make_short


@pytest.mark.online
def test_make_short_end_to_end(tmp_path):
    stages = []
    result = make_short("नमस्ते! VOIDRUSH में आपका स्वागत है। क्या तुम ready हो?", out_dir=tmp_path,
                        on_stage=lambda name, p: stages.append((name, p)))
    assert result.video.exists()
    assert abs(media_duration(result.video) - result.duration) < 0.2
    assert [w.text for w in result.words][-1] == "हो?"
    assert stages[-1] == ("done", 1.0)
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["words"] == len(result.words)
