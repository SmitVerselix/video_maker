from app.setup_keys import _set, _value


def test_set_replaces_existing_key():
    lines = ["# comment", "GEMINI_API_KEY=", "PORT=8000"]
    lines = _set(lines, "GEMINI_API_KEY", "abc")
    assert _value(lines, "GEMINI_API_KEY") == "abc"
    assert lines[0] == "# comment" and lines[2] == "PORT=8000"


def test_set_appends_missing_key():
    assert _set(["PORT=8000"], "PEXELS_API_KEY", "xyz")[-1] == "PEXELS_API_KEY=xyz"
