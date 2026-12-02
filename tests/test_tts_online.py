import pytest

from app.media import media_duration
from app.pipeline.tts import VOICES, synthesize


@pytest.mark.online
@pytest.mark.parametrize("voice", list(VOICES))
def test_hindi_voice_returns_word_timings(tmp_path, voice):
    out = tmp_path / "v.mp3"
    words = synthesize("MrBeast इतना बड़ा YouTuber कैसे बना?", out, voice)
    texts = [w.text for w in words]
    assert "MrBeast" in texts and "YouTuber" in texts
    assert all(w.end >= w.start for w in words)
    assert [w.start for w in words] == sorted(w.start for w in words)
    assert words[-1].end <= media_duration(out) + 0.5
