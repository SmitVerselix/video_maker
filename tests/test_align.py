from app.pipeline.align import align, clean_script
from app.pipeline.tts import Word


def W(text, start, end):
    return Word(text, start, end)


def test_keeps_question_mark_drops_other_punctuation_and_marks_breaks():
    words = [W("Jimmy", 0.1, 0.5), W("Donaldson", 0.5, 1.2), W("कौन", 1.5, 1.8), W("है", 1.8, 2.0)]
    out = align("Jimmy Donaldson, कौन है?", words, 2.5)
    assert [w.text for w in out] == ["Jimmy", "Donaldson", "कौन", "है?"]
    assert [w.break_after for w in out] == [False, True, False, True]
    assert (out[1].start, out[1].end) == (0.5, 1.2)


def test_hindi_danda_and_standalone_punctuation_mark_breaks():
    words = [W("नाम", 0, 0.4), W("है", 0.4, 0.6), W("फिर", 1.0, 1.3)]
    out = align("नाम है। — फिर", words, 1.5)
    assert [w.text for w in out] == ["नाम", "है", "फिर"]
    assert out[1].break_after


def test_token_split_by_tts_uses_first_start_and_last_end():
    words = [W("अलग", 0.0, 0.3), W("अलग", 0.3, 0.6), W("तरह", 0.7, 1.0)]
    out = align("अलग-अलग तरह", words, 1.2)
    assert [w.text for w in out] == ["अलग-अलग", "तरह"]
    assert (out[0].start, out[0].end) == (0.0, 0.6)


def test_unmatched_tokens_are_interpolated_between_neighbours():
    words = [W("one", 0.0, 1.0), W("four", 4.0, 5.0)]
    out = align("one two three four", words, 6.0)
    assert [round(w.start, 2) for w in out] == [0.0, 1.0, 2.5, 4.0]
    assert all(out[i].start <= out[i + 1].start for i in range(len(out) - 1))


def test_trailing_unmatched_tokens_fill_to_audio_end():
    out = align("hello world", [W("hello", 0.0, 0.5)], 2.0)
    assert out[1].start == 0.5 and out[1].end == 2.0


def test_matching_is_case_and_unicode_normalisation_insensitive():
    # "ड़" as one code point vs ड + nukta
    out = align("MRBEAST बड़ा", [W("mrbeast", 0, 1), W("बड़ा", 1, 2)], 2.0)
    assert [(w.start, w.end) for w in out] == [(0, 1), (1, 2)]


def test_clean_script_strips_markdown_and_whitespace():
    assert clean_script("  **Hook:**\n\n“नमस्ते”   दुनिया ​ ") == "Hook: “नमस्ते” दुनिया"
