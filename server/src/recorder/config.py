"""Central configuration.

Layers, lowest to highest precedence:
  config/base.yaml  <  config/profiles/$RECORDER_PROFILE.yaml  <  env RECORDER__SECTION__KEY=value
Secrets (database URL, relay tokens) only come from the environment, never from YAML files.
Every tunable lives here so that the same code runs on every machine (laptop-cpu, home-gpu…).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

SERVER_DIR = Path(__file__).resolve().parents[2]  # server/src/recorder/config.py -> server/


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppCfg(_Cfg):
    timezone: str = "Europe/Paris"
    language: str = "fr"


class WebCfg(_Cfg):
    session_days: int = 30
    cookie_secure: Literal["auto", "always", "never"] = "auto"  # auto: Secure when the request came over HTTPS
    free_login_attempts: int = 5  # per client address, within `login_window_s`; each one after that waits longer
    login_window_s: float = 300
    max_login_delay_s: float = 30  # the wait added by one attempt is at most this
    max_login_wait_s: float = 120  # an attempt that would wait longer is refused (429)


class IngestCfg(_Cfg):
    max_chunk_bytes: int = 4_000_000
    spool_dir: str = "/spool"
    spool_max_bytes: int = 400_000_000
    retry_after_s: int = 30
    sample_rate: int = 16_000


class WindowCfg(_Cfg):
    length_s: float = 300
    max_gap_s: float = 30
    idle_flush_s: float = 120
    max_attempts: int = 3
    retry_delay_s: float = 60
    lease_s: float = 900
    poll_s: float = 2


class SttCfg(_Cfg):
    model: str = "large-v3-turbo"
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    compute_type: str = "int8"
    cpu_threads: int = 8
    beam_size: int = 1
    language: str | None = "fr"
    vocabulary: list[str] = Field(default_factory=list)
    vad_filter: bool = True
    vad_min_silence_ms: int = 500
    word_timestamps: bool = True
    condition_on_previous_text: bool = False
    max_no_speech_prob: float = 0.6
    min_avg_logprob: float = -1.0
    hallucination_blocklist: list[str] = Field(default_factory=list)


class ConversationCfg(_Cfg):
    gap_s: float = 120
    min_s: float = 30
    short_gap_s: float = 300
    max_s: float = 1800


class DiarizationCfg(_Cfg):
    enabled: bool = True
    pipeline: str = "pyannote/speaker-diarization-community-1"
    device: Literal["cpu", "cuda"] = "cpu"
    cpu_threads: int = 8
    batch_size: int = 1
    min_speakers: int = 1
    max_speakers: int = 8


class SpeakersCfg(_Cfg):
    match_threshold: float = 0.65
    uncertain_below: float = 0.75
    min_speech_s: float = 5
    max_embeddings_per_voice: int = Field(20, ge=1)
    name_min_evidence: int = Field(3, ge=1)
    suggest_names: bool = True


class LlmCfg(_Cfg):
    base_url: str = "http://ollama:11434"
    model: str = "qwen3.5:9b"
    keep_alive: str = "30m"
    context_tokens: int = Field(8192, ge=2048)
    answer_tokens: int = Field(1024, ge=64)  # a model that loops stops here, instead of at the end of the context
    timeout_s: float = Field(600, gt=0)
    retry_s: float = Field(300, ge=0)  # after Ollama failed, try again this much later


class EmbeddingsCfg(_Cfg):
    model: str = "bge-m3"


class GpuCfg(_Cfg):
    handoff: bool = False


class Secrets(BaseModel):
    database_url: str = "postgresql+psycopg://recorder:recorder@localhost:5432/recorder"
    relay_tokens: dict[str, str] = Field(default_factory=dict)  # relay_id -> token
    web_password_hash: str = ""  # argon2 hash of the web UI password; empty: nobody can log in
    session_secret: str = ""  # signs the session cookie; empty: random at each start


class Settings(_Cfg):
    profile: str = ""
    app: AppCfg = AppCfg()
    web: WebCfg = WebCfg()
    ingest: IngestCfg = IngestCfg()
    window: WindowCfg = WindowCfg()
    stt: SttCfg = SttCfg()
    conversation: ConversationCfg = ConversationCfg()
    diarization: DiarizationCfg = DiarizationCfg()
    speakers: SpeakersCfg = SpeakersCfg()
    llm: LlmCfg = LlmCfg()
    embeddings: EmbeddingsCfg = EmbeddingsCfg()
    gpu: GpuCfg = GpuCfg()
    secrets: Secrets = Secrets()


ENV_PREFIX = "RECORDER__"


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def env_overrides(environ: dict[str, str]) -> dict[str, Any]:
    """RECORDER__STT__MODEL=small -> {"stt": {"model": "small"}}. Values are parsed as YAML scalars."""
    out: dict[str, Any] = {}
    for name, raw in environ.items():
        if not name.startswith(ENV_PREFIX):
            continue
        path = [p.lower() for p in name[len(ENV_PREFIX) :].split("__") if p]
        if not path:
            continue
        node = out
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = yaml.safe_load(raw) if raw != "" else ""
    return out


def parse_relay_tokens(raw: str) -> dict[str, str]:
    """ "relay-laptop:tokA,relay-phone:tokB" -> {"relay-laptop": "tokA", "relay-phone": "tokB"}."""
    tokens: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        relay, sep, token = item.partition(":")
        if not sep or not relay.strip() or not token.strip():
            raise ValueError(f"RELAY_TOKENS entry must be relay-id:token, got {item!r}")
        tokens[relay.strip()] = token.strip()
    return tokens


def config_dir() -> Path:
    env = os.environ.get("RECORDER_CONFIG_DIR")
    return Path(env) if env else SERVER_DIR / "config"


def load_settings(environ: dict[str, str] | None = None, cfg_dir: Path | None = None) -> Settings:
    environ = dict(os.environ if environ is None else environ)
    cfg_dir = cfg_dir or config_dir()
    data: dict[str, Any] = yaml.safe_load((cfg_dir / "base.yaml").read_text(encoding="utf-8")) or {}
    profile = environ.get("RECORDER_PROFILE", "").strip()
    if profile:
        profile_file = cfg_dir / "profiles" / f"{profile}.yaml"
        if not profile_file.exists():
            raise FileNotFoundError(f"RECORDER_PROFILE={profile} but {profile_file} does not exist")
        data = deep_merge(data, yaml.safe_load(profile_file.read_text(encoding="utf-8")) or {})
    data = deep_merge(data, env_overrides(environ))
    data["profile"] = profile
    data["secrets"] = Secrets(
        database_url=environ.get("DATABASE_URL", Secrets().database_url),
        relay_tokens=parse_relay_tokens(environ.get("RELAY_TOKENS", "")),
        web_password_hash=environ.get("WEB_PASSWORD_HASH", "").strip(),
        session_secret=environ.get("SESSION_SECRET", "").strip(),
    ).model_dump()
    return Settings.model_validate(data)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
