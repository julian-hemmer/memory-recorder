"""Login for the web UI: one password (argon2 hash in `.env`) and a session cookie.

Every page needs the session except `/login`, `/healthz` and the static files; `/ingest` has its own relay tokens.

The cookie holds a random session id, signed so that nobody can make one up. The id also has a row in `web_sessions`:
deleting it (logout, `recorder sessions revoke`, a new password) ends that session on the server, whatever the browser
still holds.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from ..config import Settings, WebCfg
from ..db.models import WebSession
from .forms import read_form

log = logging.getLogger(__name__)

COOKIE = "session"
PUBLIC_PATHS = {"/login", "/healthz", "/ingest"}
PUBLIC_PREFIXES = ("/static/",)
PRIVATE = {"Cache-Control": "no-store"}
VERSION = "v2"
MAX_TRACKED_CLIENTS = 1000


class SessionSigner:
    """`v2.<id>.<expiry>.<signature>`: made by the server, for a limited time, or not valid."""

    def __init__(self, secret: bytes, max_age_s: float) -> None:
        self.secret = secret
        self.max_age_s = max_age_s

    def _sign(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode(), hashlib.sha256).hexdigest()

    def issue(self, session_id: str, now: float | None = None) -> str:
        payload = f"{VERSION}.{session_id}.{int((time.time() if now is None else now) + self.max_age_s)}"
        return f"{payload}.{self._sign(payload)}"

    def read(self, token: str | None, now: float | None = None) -> str | None:
        """The session id of a genuine, unexpired cookie; None otherwise."""
        if not token:
            return None
        payload, _, signature = token.rpartition(".")
        version, _, rest = payload.partition(".")
        session_id, _, expiry = rest.partition(".")
        if version != VERSION or not session_id or not expiry.isdigit():
            return None
        if not hmac.compare_digest(signature, self._sign(payload)):
            return None
        return session_id if int(expiry) > (time.time() if now is None else now) else None


class SessionStore:
    """The sessions that are still open."""

    def __init__(self, sessions: sessionmaker[Session], password_hash: str, max_age_s: float) -> None:
        self.sessions = sessions
        self.max_age_s = max_age_s
        # Whoever changes the password ends every session opened with the previous one.
        self.tag = hashlib.sha256(password_hash.encode()).hexdigest()[:16]

    def create(self) -> str:
        session_id = secrets.token_urlsafe(24)
        now = datetime.now(UTC)
        with self.sessions.begin() as session:
            session.execute(delete(WebSession).where(WebSession.expires_at < now))
            session.add(
                WebSession(id=session_id, expires_at=now + timedelta(seconds=self.max_age_s), password_tag=self.tag)
            )
        return session_id

    def is_open(self, session_id: str) -> bool:
        with self.sessions() as session:
            row = session.get(WebSession, session_id)
            return row is not None and row.password_tag == self.tag and row.expires_at > datetime.now(UTC)

    def close(self, session_id: str) -> None:
        with self.sessions.begin() as session:
            session.execute(delete(WebSession).where(WebSession.id == session_id))


def close_all(sessions: sessionmaker[Session]) -> int:
    """Log everybody out. How many sessions were open."""
    with sessions.begin() as session:
        count = len(session.scalars(select(WebSession.id)).all())
        session.execute(delete(WebSession))
    return count


@dataclass
class _Client:
    attempts: list[float] = field(default_factory=list)
    next_free: float = 0.0


class LoginLimiter:
    """Slows down the passwords tried from one address, and never refuses the right one outright.

    The first `free` attempts in a window cost nothing; each one after that waits for the previous ones, one second
    longer each time, up to `max_delay_s`. The attempts of an address are served one at a time, so trying many at once
    does not help. If the wait would exceed `max_wait_s`, the attempt is refused (None).
    """

    def __init__(self, cfg: WebCfg) -> None:
        self.cfg = cfg
        self.clients: dict[str, _Client] = {}

    def _forget_idle(self, now: float) -> None:
        for address, client in list(self.clients.items()):
            client.attempts = [at for at in client.attempts if now - at <= self.cfg.login_window_s]
            if not client.attempts and client.next_free <= now:
                del self.clients[address]

    def reserve(self, address: str, now: float | None = None) -> float | None:
        """Seconds to wait before checking the password, or None when there is too much waiting already."""
        now = time.monotonic() if now is None else now
        if address not in self.clients and len(self.clients) >= MAX_TRACKED_CLIENTS:
            self._forget_idle(now)
        client = self.clients.setdefault(address, _Client())
        client.attempts = [at for at in client.attempts if now - at <= self.cfg.login_window_s]
        start = max(now, client.next_free)
        if start - now > self.cfg.max_login_wait_s:
            return None
        client.attempts.append(now)
        over = len(client.attempts) - self.cfg.free_login_attempts
        client.next_free = start + (min(self.cfg.max_login_delay_s, 2.0 ** (over - 1)) if over > 0 else 0.0)
        return start - now

    def succeeded(self, address: str) -> None:
        self.clients.pop(address, None)


def safe_next(target: str) -> str:
    """Where to go after login: a path of this site, never another site."""
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def client_of(request: Request) -> str:
    """The visitor's address. Behind a proxy it is the proxy's, unless uvicorn trusts it (`FORWARDED_ALLOW_IPS`)."""
    return request.client.host if request.client else "unknown"


def install_login(
    app: FastAPI, settings: Settings, templates: Jinja2Templates, db_sessions: sessionmaker[Session]
) -> None:
    password_hash = settings.secrets.web_password_hash
    secret = settings.secrets.session_secret
    if not secret:
        log.warning("SESSION_SECRET is not set: everybody is logged out each time the server restarts")
    max_age_s = settings.web.session_days * 86_400
    signer = SessionSigner((secret or secrets.token_hex(32)).encode(), max_age_s)
    store = SessionStore(db_sessions, password_hash, max_age_s)
    limiter = LoginLimiter(settings.web)
    hasher = PasswordHasher()
    if not password_hash:
        log.warning("WEB_PASSWORD_HASH is not set: nobody can log in to the web UI (server/README.md)")

    def password_matches(password: str) -> bool:
        if not password_hash:
            return False
        try:
            return hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False

    def cookie_is_secure(request: Request) -> bool:
        match settings.web.cookie_secure:
            case "always":
                return True
            case "never":
                return False
            case _:
                return request.url.scheme == "https"

    async def open_session_id(request: Request) -> str | None:
        session_id = signer.read(request.cookies.get(COOKIE))
        if session_id is not None and await run_in_threadpool(store.is_open, session_id):
            return session_id
        return None

    def page(
        request: Request, status: int, next_path: str, error: str = "", headers: dict[str, str] | None = None
    ) -> HTMLResponse:
        context = {"next": next_path, "error": error, "configured": bool(password_hash)}
        return templates.TemplateResponse(request, "login.html", context, status, {**PRIVATE, **(headers or {})})

    @app.middleware("http")
    async def require_session(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if is_public(request.url.path) or await open_session_id(request) is not None:
            return await call_next(request)
        if request.headers.get("hx-request"):  # htmx would swap the login page into <main>
            return Response(status_code=401, headers={"HX-Redirect": "/login", **PRIVATE})
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        next_query = "" if target == "/" else "?" + str(request.url.include_query_params(next=target).query)
        return RedirectResponse(f"/login{next_query}", 303, headers=PRIVATE)

    router = APIRouter()

    @router.get("/login")
    async def login_form(request: Request, next_path: Annotated[str, Query(alias="next")] = "/") -> Response:
        if await open_session_id(request) is not None:
            return RedirectResponse(safe_next(next_path), 303, headers=PRIVATE)
        return page(request, 200, safe_next(next_path))

    @router.post("/login")
    async def login(request: Request) -> Response:
        fields = await read_form(request)
        password = fields.get("password", "")
        next_path = safe_next(fields.get("next", "/"))
        client = client_of(request)
        wait_s = limiter.reserve(client)
        if wait_s is None:
            log.warning("login refused for %s: too many attempts waiting", client)
            retry = {"Retry-After": str(int(settings.web.max_login_wait_s))}
            return page(request, 429, next_path, "Trop d'essais. Réessayez dans quelques minutes.", retry)
        if wait_s:
            await asyncio.sleep(wait_s)
        if not await run_in_threadpool(password_matches, password):  # argon2 is slow on purpose: not on the event loop
            log.warning("login failed from %s", client)
            return page(request, 401, next_path, "Mot de passe incorrect.")
        limiter.succeeded(client)
        session_id = await run_in_threadpool(store.create)
        response = RedirectResponse(next_path, 303, headers=PRIVATE)
        response.set_cookie(
            COOKIE,
            signer.issue(session_id),
            max_age=int(max_age_s),
            httponly=True,
            samesite="strict",
            secure=cookie_is_secure(request),
        )
        return response

    @router.post("/logout")
    async def logout(request: Request) -> Response:
        session_id = signer.read(request.cookies.get(COOKIE))
        if session_id is not None:
            await run_in_threadpool(store.close, session_id)
        response = RedirectResponse("/login", 303, headers=PRIVATE)
        response.delete_cookie(COOKIE, httponly=True, samesite="strict")
        return response

    app.include_router(router)
