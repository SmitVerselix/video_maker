"""VOIDRUSH Video Maker web app."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import settings_store
from app.config import get_settings
from app.doctor import online_service_checks, run_checks

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}

app = FastAPI(title="VOIDRUSH Video Maker")


def same_origin(request: Request) -> None:
    """Block requests from other websites (CSRF) and from other host names (DNS rebinding).

    State-changing endpoints only accept JSON sent by our own pages: a cross-site
    page can't send JSON here without a CORS preflight, which we never allow.
    """
    host = request.headers.get("host", "")
    hostname = host.split("]")[0] + "]" if host.startswith("[") else host.rsplit(":", 1)[0]
    if hostname not in LOCAL_HOSTS | {get_settings().host}:
        raise HTTPException(403, "Forbidden host")
    origin = request.headers.get("origin")
    if origin is not None and origin != f"http://{host}":
        raise HTTPException(403, "Cross-site request blocked")
    if request.method == "POST" and not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(415, "Send JSON")


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return TEMPLATES.TemplateResponse(request, "status.html", {"checks": run_checks(online=False), "page": "status"})


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return TEMPLATES.TemplateResponse(request, "settings.html", {"fields": settings_store.describe(), "page": "settings"})


@app.get("/api/health")
def health(online: bool = False):
    checks = run_checks(online=online)
    return {"ok": all(c.ok for c in checks if c.required), "checks": [asdict(c) for c in checks]}


class SettingsUpdate(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)


@app.get("/api/settings", dependencies=[Depends(same_origin)])
def get_settings_api():
    return {"fields": settings_store.describe()}


@app.post("/api/settings", dependencies=[Depends(same_origin)])
def save_settings(update: SettingsUpdate):
    try:
        changed = settings_store.save(update.values, update.clear)
    except settings_store.SettingsError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"changed": changed, "fields": settings_store.describe()}


@app.post("/api/settings/test", dependencies=[Depends(same_origin)])
def test_settings():
    checks = online_service_checks()
    return {"checks": [asdict(c) for c in checks]}
