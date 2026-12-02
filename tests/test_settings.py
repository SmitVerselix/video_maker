import os
import stat
import sys

import pytest
from fastapi.testclient import TestClient

from app import config, settings_store
from app.main import app

KEY = "AIzaSyTestKey1234567890abcd"


@pytest.fixture(autouse=True)
def env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# my comment\nGEMINI_API_KEY=\nPORT=8000\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", path)
    monkeypatch.setattr(config, "_PROCESS_ENV", {})
    config.reload_settings()
    yield path
    config.get_settings.cache_clear()


@pytest.fixture
def client():
    return TestClient(app, base_url="http://127.0.0.1:8000")


def test_save_writes_env_keeps_comments_and_applies_immediately(env_file):
    changed = settings_store.save({"GEMINI_API_KEY": KEY, "PEXELS_API_KEY": "pexels_key_123456"})
    assert set(changed) == {"GEMINI_API_KEY", "PEXELS_API_KEY"}
    text = env_file.read_text()
    assert "# my comment" in text and "PORT=8000" in text and f"GEMINI_API_KEY={KEY}" in text
    assert config.get_settings().gemini_api_key == KEY  # no restart needed


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_env_file_is_owner_only(env_file):
    settings_store.save({"GEMINI_API_KEY": KEY})
    assert stat.S_IMODE(os.stat(env_file).st_mode) == 0o600


def test_blank_secret_keeps_existing_key_and_clear_removes_it():
    settings_store.save({"GEMINI_API_KEY": KEY})
    assert settings_store.save({"GEMINI_API_KEY": ""}) == []
    assert config.get_settings().gemini_api_key == KEY
    settings_store.save({}, clear=["GEMINI_API_KEY"])
    assert config.get_settings().gemini_api_key == ""


@pytest.mark.parametrize("name,value", [
    ("GEMINI_API_KEY", "has space inside"), ("GEMINI_API_KEY", "short"), ("GEMINI_API_KEY", "a\nb=c"),
    ("AI_IMAGES_PER_VIDEO", "99"), ("AI_IMAGES_PER_VIDEO", "two"), ("DEFAULT_VOICE", "en-US-Fake"),
    ("HOST", "0.0.0.0"),
])
def test_invalid_values_are_rejected_without_echoing_secrets(name, value):
    with pytest.raises(settings_store.SettingsError) as e:
        settings_store.save({name: value})
    assert value not in str(e.value) or name != "GEMINI_API_KEY"


@pytest.mark.parametrize("key", [
    "AIzaSyTestKey1234567890abcd",          # classic Google key
    "AQ.Ab8Example_key-with.dots-123456",   # newer Google key format with dots
    "563492ad6f91700001000001abcdef",       # Pexels-style hex
    "12345678-abcdef0123456789abcdef01",    # Pixabay-style
])
def test_real_key_formats_are_accepted(key):
    settings_store.save({"GEMINI_API_KEY": key})
    assert config.get_settings().gemini_api_key == key


def test_describe_masks_secrets():
    settings_store.save({"GEMINI_API_KEY": KEY})
    gem = next(f for f in settings_store.describe() if f["name"] == "GEMINI_API_KEY")
    assert gem["display"] == "set, ends with …abcd" and KEY not in str(settings_store.describe())


def test_environment_variable_overrides_and_is_reported(monkeypatch):
    monkeypatch.setattr(config, "_PROCESS_ENV", {"PEXELS_API_KEY": "from_shell_123456"})
    config.reload_settings()
    pex = next(f for f in settings_store.describe() if f["name"] == "PEXELS_API_KEY")
    assert pex["from_environment"] and config.get_settings().pexels_api_key == "from_shell_123456"


# ---------- HTTP API ----------

def test_settings_page_never_contains_the_key(client):
    settings_store.save({"GEMINI_API_KEY": KEY})
    html = client.get("/settings").text
    assert KEY not in html and "…abcd" in html


def test_api_save_and_error(client):
    r = client.post("/api/settings", json={"values": {"PIXABAY_API_KEY": "pixabay_key_98765"}})
    assert r.status_code == 200 and r.json()["changed"] == ["PIXABAY_API_KEY"]
    assert "pixabay_key_98765" not in r.text
    bad = client.post("/api/settings", json={"values": {"AI_IMAGES_PER_VIDEO": "abc"}})
    assert bad.status_code == 400 and "whole number" in bad.json()["error"]


def test_cross_site_requests_are_blocked(client):
    evil = client.post("/api/settings", json={"values": {"GEMINI_API_KEY": KEY}},
                       headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    form = client.post("/api/settings", content="values=x", headers={"Content-Type": "text/plain"})
    assert form.status_code == 415
    rebinding = client.post("/api/settings", json={}, headers={"Host": "attacker.example"})
    assert rebinding.status_code == 403
    assert config.get_settings().gemini_api_key == ""


def test_test_endpoint_with_no_keys_returns_nothing(client):
    r = client.post("/api/settings/test", json={})
    assert r.status_code == 200 and r.json() == {"checks": []}
