from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.middleware.sessions import SessionMiddleware

from recorder import logs
from recorder.api import ingest, web
from recorder.api.auth import LoginRequired
from recorder.config import get_settings
from recorder.db import get_engine

log = logging.getLogger(__name__)


def web_dir() -> Path:
    env = os.environ.get("RECORDER_WEB_DIR")
    return Path(env) if env else Path(__file__).resolve().parents[3] / "web"


def create_app() -> FastAPI:
    logs.setup()
    settings = get_settings()
    app = FastAPI(title="memory recorder", docs_url=None, redoc_url=None, openapi_url=None)

    secret = settings.secrets.session_secret
    if not secret:
        log.warning("SESSION_SECRET is not set: using a random one (logins reset on restart)")
        secret = secrets.token_urlsafe(32)
    if not settings.secrets.web_password_hash:
        log.warning("WEB_PASSWORD_HASH is not set: web login is impossible (see `recorder hash-password`)")
    app.add_middleware(SessionMiddleware, secret_key=secret, max_age=settings.web.session_days * 86400,
                       same_site="strict", https_only=settings.web.https_only_cookies, session_cookie="recorder")

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired) -> Response:
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=303)

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        with get_engine().connect() as conn:
            conn.execute(text("select 1"))
        return JSONResponse({"ok": True})

    wd = web_dir()
    app.mount("/static", StaticFiles(directory=wd / "static"), name="static")
    web.init_templates(wd / "templates")
    app.include_router(ingest.router)
    app.include_router(web.router)
    return app


app = create_app()
