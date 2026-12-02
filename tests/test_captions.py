from PIL import Image

from app.pipeline.align import CaptionWord
from app.pipeline.captions import CaptionRenderer, group_words


def cw(text, start, end, brk=False):
    return CaptionWord(text, start, end, brk)


def test_groups_respect_max_words_and_punctuation():
    words = [cw("a", 0, .2), cw("b", .2, .4, True), cw("c", .4, .6), cw("d", .6, .8), cw("e", .8, 1), cw("f", 1, 1.2)]
    groups = group_words(words, max_words=3)
    assert [[w.text for w in g.words] for g in groups] == [["a", "b"], ["c", "d", "e"], ["f"]]


def test_long_pause_starts_new_group_and_hides_caption_in_between():
    words = [cw("एक", 0, .3), cw("दो", 2.0, 2.3)]
    g1, g2 = group_words(words, max_words=3)
    assert g1.end < g2.start  # caption disappears during the silence


def test_short_gap_keeps_caption_until_next_group():
    words = [cw("a", 0, .2, True), cw("b", .3, .5)]
    g1, g2 = group_words(words, max_words=3)
    assert g1.end == g2.start


def test_very_long_words_wrap_to_two_lines():
    words = [cw("Entertainment", 0, .5), cw("प्रतिस्पर्धात्मक", .5, 1), cw("Unbelievable", 1, 1.5)]
    groups = group_words(words, max_words=3)
    assert any(len(g.lines) == 2 for g in groups)


def test_renderer_draws_only_while_a_group_is_visible():
    words = [cw("नमस्ते", 0.5, 1.0), cw("दुनिया", 1.0, 1.4)]
    r = CaptionRenderer(group_words(words), (1080, 1920))
    blank = Image.new("RGB", (1080, 1920), (10, 10, 10))

    before = blank.copy(); r.draw(before, 0.2)
    during = blank.copy(); r.draw(during, 1.2)
    after = blank.copy(); r.draw(after, 3.0)
    assert before.tobytes() == blank.tobytes()
    assert during.tobytes() != blank.tobytes()
    assert after.tobytes() == blank.tobytes()


def test_active_word_changes_the_image():
    words = [cw("नमस्ते", 0.0, 0.5), cw("दुनिया", 0.5, 1.0)]
    r = CaptionRenderer(group_words(words), (1080, 1920))
    a = Image.new("RGB", (1080, 1920)); r.draw(a, 0.3)
    b = Image.new("RGB", (1080, 1920)); r.draw(b, 0.8)
    assert a.tobytes() != b.tobytes()
