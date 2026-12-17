"""Login for the web UI: one password (argon2 hash in `.env`) and a signed session cookie.

Every page needs the session except `/login`, `/healthz` and the static files; `/ingest` has its own relay tokens.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs, urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..config import Settings

log = logging.getLogger(__name__)

COOKIE = "session"
PUBLIC_PATHS = {"/login", "/healthz", "/ingest"}
PUBLIC_PREFIXES = ("/static/",)
MAX_FORM_BYTES = 4096
PRIVATE = {"Cache-Control": "no-store"}
VERSION = "v1"


class SessionSigner:
    """`v1.<expiry>.<signature>`: valid until the expiry, and only for whoever holds the secret."""

    def __init__(self, secret: bytes, max_age_s: float) -> None:
        self.secret = secret
        self.max_age_s = max_age_s

    def _sign(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode(), hashlib.sha256).hexdigest()

    def issue(self, now: float | None = None) -> str:
        payload = f"{VERSION}.{int((time.time() if now is None else now) + self.max_age_s)}"
        return f"{payload}.{self._sign(payload)}"

    def valid(self, token: str | None, now: float | None = None) -> bool:
        if not token:
            return False
        payload, _, signature = token.rpartition(".")
        version, _, expiry = payload.partition(".")
        if version != VERSION or not expiry.isdigit() or not hmac.compare_digest(signature, self._sign(payload)):
            return False
        return int(expiry) > (time.time() if now is None else now)


class LoginLimiter:
    """Failed attempts per client address: after `limit` of them within `window_s`, the next ones are refused."""

    def __init__(self, limit: int, window_s: float) -> None:
        self.limit = limit
        self.window_s = window_s
        self.failures: defaultdict[str, deque[float]] = defaultdict(deque)

    def _recent(self, client: str, now: float) -> deque[float]:
        recent = self.failures[client]
        while recent and now - recent[0] > self.window_s:
            recent.popleft()
        if not recent:
            self.failures.pop(client, None)
        return recent

    def blocked(self, client: str, now: float | None = None) -> bool:
        return len(self._recent(client, time.time() if now is None else now)) >= self.limit

    def failed(self, client: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._recent(client, now)
        self.failures[client].append(now)

    def succeeded(self, client: str) -> None:
        self.failures.pop(client, None)


def safe_next(target: str) -> str:
    """Where to go after login: a path of this site, never another site."""
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


def client_of(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def install_login(app: FastAPI, settings: Settings, templates: Jinja2Templates) -> None:
    password_hash = settings.secrets.web_password_hash
    secret = settings.secrets.session_secret
    if not secret:
        log.warning("SESSION_SECRET is not set: everybody is logged out each time the server restarts")
    signer = SessionSigner((secret or secrets.token_hex(32)).encode(), settings.web.session_days * 86_400)
    limiter = LoginLimiter(settings.web.max_login_failures, settings.web.login_window_s)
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

    def page(request: Request, status: int, next_path: str, error: str = "") -> HTMLResponse:
        context = {"next": next_path, "error": error, "configured": bool(password_hash)}
        return templates.TemplateResponse(request, "login.html", context, status, PRIVATE)

    @app.middleware("http")
    async def require_session(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if is_public(request.url.path) or signer.valid(request.cookies.get(COOKIE)):
            return await call_next(request)
        if request.headers.get("hx-request"):  # htmx would swap the login page into <main>
            return Response(status_code=401, headers={"HX-Redirect": "/login", **PRIVATE})
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        next_query = "" if target == "/" else "?" + str(request.url.include_query_params(next=target).query)
        return RedirectResponse(f"/login{next_query}", 303, headers=PRIVATE)

    router = APIRouter()

    @router.get("/login")
    def login_form(request: Request, next: str = "/") -> Response:
        if signer.valid(request.cookies.get(COOKIE)):
            return RedirectResponse(safe_next(next), 303, headers=PRIVATE)
        return page(request, 200, safe_next(next))

    @router.post("/login")
    async def login(request: Request) -> Response:
        body = bytearray()
        async for part in request.stream():
            body += part
            if len(body) > MAX_FORM_BYTES:
                return Response(status_code=413)
        fields = parse_qs(body.decode("utf-8", "replace"))
        password = fields.get("password", [""])[0]
        next_path = safe_next(fields.get("next", ["/"])[0])
        client = client_of(request)
        if limiter.blocked(client):
            log.warning("login refused for %s: too many failures", client)
            return page(request, 429, next_path, "Trop d'essais. Réessayez dans quelques minutes.")
        if not password_matches(password):
            limiter.failed(client)
            log.warning("login failed from %s", client)
            return page(request, 401, next_path, "Mot de passe incorrect.")
        limiter.succeeded(client)
        response = RedirectResponse(next_path, 303, headers=PRIVATE)
        response.set_cookie(
            COOKIE,
            signer.issue(),
            max_age=int(signer.max_age_s),
            httponly=True,
            samesite="strict",
            secure=is_https(request),
        )
        return response

    @router.post("/logout")
    def logout() -> Response:
        response = RedirectResponse("/login", 303, headers=PRIVATE)
        response.delete_cookie(COOKIE, httponly=True, samesite="strict")
        return response

    app.include_router(router)
