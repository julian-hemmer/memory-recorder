"""Single-user web login (argon2 hash in .env) with a signed session cookie."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request

_hasher = PasswordHasher()


class LoginRequired(Exception):
    pass


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def check_password(stored_hash: str, password: str) -> bool:
    if not stored_hash:
        return False
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def require_user(request: Request) -> None:
    if not request.session.get("user"):
        raise LoginRequired()
