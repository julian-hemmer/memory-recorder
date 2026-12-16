"""What `relay run` reads: `relay.toml`, and the token in `relay.token` next to it."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import httpx

KEYS = {"server", "relay_id", "pin"}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    server: str
    relay_id: str
    pin: str  # BLE address
    token: str = field(repr=False)


def default_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "memory-recorder" / "relay.toml"


def load(path: Path) -> Config:
    try:
        with path.open("rb") as f:
            values = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"{path} does not exist: see relay/README.md for what to put in it") from None
    except (OSError, ValueError) as exc:  # ValueError: not TOML, or not UTF-8
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if unknown := values.keys() - KEYS:
        raise ConfigError(f"{path}: unknown setting {', '.join(sorted(unknown))}")
    for key in sorted(KEYS):
        if not isinstance(values.get(key), str):
            raise ConfigError(f"{path}: {key} is missing, or is not a string")
    try:
        check_server_url(values["server"])
    except ValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    if not re.fullmatch(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", values["pin"]):
        raise ConfigError(f"{path}: pin must be a BLE address like F4:12:FA:01:02:03, from `relay scan`")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", values["relay_id"]):
        raise ConfigError(f"{path}: relay_id must be 1 to 64 letters, digits, _ or -")
    return Config(**values, token=_load_token(path.with_suffix(".token")))


def _load_token(path: Path) -> str:
    try:
        with path.open(encoding="ascii") as f:
            mode = os.fstat(f.fileno()).st_mode & 0o777
            token = f.read().strip()
    except FileNotFoundError:
        raise ConfigError(f"{path} does not exist: put this relay's token in it, with mode 600") from None
    except UnicodeDecodeError:  # its message would quote the token
        raise ConfigError(f"{path}: the token must be ASCII") from None
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if mode & 0o077:
        raise ConfigError(f"{path} can be read by other users (mode {mode:o}): chmod 600 {path}")
    if not re.fullmatch(r"[!-~]+", token):
        raise ConfigError(f"{path} must contain the token and nothing else")
    return token


def check_server_url(text: str) -> None:
    """Checked early: the forwarder would take a bad URL for an unreachable server and retry forever."""
    try:
        url = httpx.URL(text)
    except httpx.InvalidURL as exc:
        raise ValueError(f"{exc}: {text!r}") from exc
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError(f"not an http(s) URL: {text!r}")
