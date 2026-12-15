"""FastAPI application: the web UI and POST /ingest (docs/protocol/ingest.md)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__
from ..audio.spool import Spool
from ..config import SERVER_DIR, Settings, get_settings
from ..db import create_db_engine, create_session_factory
from ..ingest import Ingestor
from .ingest import ingest_router


def web_dir() -> Path:
    env = os.environ.get("RECORDER_WEB_DIR")
    return Path(env) if env else SERVER_DIR.parent / "web"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    engine = create_db_engine(settings.secrets.database_url)  # connects on first use
    ingestor = Ingestor(
        create_session_factory(engine),
        Spool(Path(settings.ingest.spool_dir)),
        spool_max_bytes=settings.ingest.spool_max_bytes,
        timezone=settings.app.timezone,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        engine.dispose()

    app = FastAPI(title="memory-recorder", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)
    templates = Jinja2Templates(directory=web_dir() / "templates")
    app.mount("/static", StaticFiles(directory=web_dir() / "static"), name="static")
    app.include_router(ingest_router(settings, ingestor))

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "profile": settings.profile or "default"}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "index.html", {"version": __version__})

    return app


app = create_app()
