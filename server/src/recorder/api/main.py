"""FastAPI application: the web UI and, next, POST /ingest (docs/protocol/ingest.md)."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__
from ..config import SERVER_DIR, get_settings


def web_dir() -> Path:
    env = os.environ.get("RECORDER_WEB_DIR")
    return Path(env) if env else SERVER_DIR.parent / "web"


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="memory-recorder", version=__version__, docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=web_dir() / "templates")
    app.mount("/static", StaticFiles(directory=web_dir() / "static"), name="static")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "profile": settings.profile or "default"}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "index.html", {"version": __version__})

    return app


app = create_app()
