from PIL import Image

from app.render.text import draw_text, measure, render_line, shape_glyph_ids


def test_conjunct_becomes_single_glyph():
    assert len(shape_glyph_ids("क्ष")) == 1


def test_i_matra_is_drawn_before_consonant():
    # "कि" is stored as क + ि but the ि glyph must come first visually.
    ka = shape_glyph_ids("क")[0]
    assert shape_glyph_ids("कि")[1] == ka
    assert shape_glyph_ids("कि")[0] != ka


def test_render_line_has_ink_and_metrics():
    ti = render_line("MrBeast इतना बड़ा", 64)
    assert ti.mask.getbbox() is not None
    assert ti.advance > 0
    assert 0 < ti.baseline < ti.mask.height


def test_measure_matches_render_advance():
    text = "स्क्रिप्ट creator"
    assert measure(text, 50) == render_line(text, 50).advance


def test_measure_grows_with_text():
    assert measure("नमस्ते दुनिया", 40) > measure("नमस्ते", 40) > 0


def test_draw_text_with_stroke_paints_both_colours():
    canvas = Image.new("RGBA", (600, 160), (0, 0, 0, 0))
    draw_text(canvas, (300, 110), "VOIDRUSH क्या", 64, fill=(255, 255, 255, 255),
              stroke_width=4, stroke_fill=(139, 92, 246, 255), anchor="ms")
    colours = {c for _, c in canvas.getcolors(maxcolors=1_000_000)}
    assert (255, 255, 255, 255) in colours
    assert (139, 92, 246, 255) in colours


def test_mixed_script_line_shapes_hindi_correctly():
    # A line starting with English must still shape its Hindi (ि before the consonant, conjuncts)
    from app.render.text import script_runs

    assert shape_glyph_ids("Jimmy जिन्हें") == shape_glyph_ids("Jimmy ") + shape_glyph_ids("जिन्हें")
    assert shape_glyph_ids("MrBeast कि")[-2] != shape_glyph_ids("क")[0]  # ि comes first
    assert script_runs("Jimmy जिन्हें दुनिया, MrBeast!") == [
        ("Latn", "Jimmy "), ("Deva", "जिन्हें दुनिया, "), ("Latn", "MrBeast!")]
    assert script_runs("  ") == [("Latn", "  ")]
