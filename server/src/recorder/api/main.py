"""FastAPI application: the web UI and POST /ingest (docs/protocol/ingest.md)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__
from ..audio.spool import Spool
from ..config import SERVER_DIR, Settings, get_settings
from ..db import create_db_engine, create_session_factory
from ..devices import Devices
from ..ingest import Ingestor
from ..people import People
from ..timeline import Timeline
from .auth import install_login
from .devices import devices_router
from .ingest import ingest_router
from .timeline import timeline_router
from .voices import voices_router


def web_dir() -> Path:
    env = os.environ.get("RECORDER_WEB_DIR")
    return Path(env) if env else SERVER_DIR.parent / "web"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    engine = create_db_engine(settings.secrets.database_url)  # connects on first use
    sessions = create_session_factory(engine)
    ingestor = Ingestor(
        sessions,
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
    templates.env.globals["version"] = __version__
    app.mount("/static", StaticFiles(directory=web_dir() / "static"), name="static")
    install_login(app, settings, templates, sessions)
    app.include_router(ingest_router(settings, ingestor))
    app.include_router(devices_router(templates, Devices(sessions), settings.app.timezone))
    app.include_router(voices_router(templates, People(sessions, settings.speakers, settings.app.timezone)))
    app.include_router(timeline_router(templates, Timeline(sessions), settings.app.timezone))

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "profile": settings.profile or "default"}

    return app


app = create_app()
