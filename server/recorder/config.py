"""Central configuration.

Layers, lowest to highest precedence:
  config/base.yaml  <  config/profiles/$RECORDER_PROFILE.yaml  <  env RECORDER__SECTION__KEY=value
Secrets (database URL, tokens, password hash, session secret) only come from the environment.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppCfg(_Cfg):
    timezone: str = "Europe/Paris"
    language: str = "fr"


class IngestCfg(_Cfg):
    upload_interval_s: int = 60
    max_chunk_bytes: int = 4_000_000
    spool_dir: str = "/spool"
    spool_max_bytes: int = 400_000_000
    sample_rate: int = 16000


class WindowCfg(_Cfg):
    length_s: float = 300
    idle_flush_s: float = 120
    max_gap_s: float = 30
    max_attempts: int = 3


class SttCfg(_Cfg):
    model: str = "large-v3-turbo"
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    compute_type: str = "int8"
    cpu_threads: int = 8
    beam_size: int = 1
    language: str | None = "fr"
    vad_filter: bool = True
    vad_min_silence_ms: int = 500
    word_timestamps: bool = True
    condition_on_previous_text: bool = False
    max_no_speech_prob: float = 0.6
    min_avg_logprob: float = -1.0
    hallucination_blocklist: list[str] = Field(default_factory=list)
    download_root: str = "/models/whisper"


class SegmenterCfg(_Cfg):
    split_gap_s: float = 20
    max_s: float = 180
    min_s: float = 15
    merge_gap_s: float = 60


class FewShot(_Cfg):
    text: str
    type: Literal["work", "personal"]
    rationale: str = ""


class LlmCallCfg(_Cfg):
    model: str
    temperature: float = 0.0
    num_ctx: int = 4096
    think: bool | None = False
    prompt: str


class ClassifyCfg(LlmCallCfg):
    context_chars: int = 600
    context_max_gap_s: float = 300
    include_time_hint: bool = False
    few_shot: list[FewShot] = Field(default_factory=list)


class SummarizeCfg(LlmCallCfg):
    pass


class AskCfg(LlmCallCfg):
    top_k: int = 8
    candidates: int = 20
    max_segment_chars: int = 1500


class LlmCfg(_Cfg):
    base_url: str = "http://ollama:11434"
    keep_alive: str = "30m"
    timeout_s: float = 300
    classify: ClassifyCfg
    summarize: SummarizeCfg
    ask: AskCfg


class EmbeddingsCfg(_Cfg):
    model: str = "bge-m3"
    batch_size: int = 16


class ClassificationCfg(_Cfg):
    drop_personal: bool = False
    uncertain_below: float = 0.6
    target_accuracy: float = 0.9


class DiarizationCfg(_Cfg):
    enabled: bool = False
    pipeline: str = "pyannote/speaker-diarization-community-1"
    embedding_model: str = "speechbrain/spkrec-ecapa-voxceleb"
    min_speakers: int = 1
    max_speakers: int = 6


class MatchingCfg(_Cfg):
    threshold: float = 0.70
    uncertain_below: float = 0.80
    max_embeddings_per_person: int = 10


class GpuCfg(_Cfg):
    handoff: bool = False


class WorkerCfg(_Cfg):
    poll_s: float = 2
    classify_batch: int = 4
    summarize_batch: int = 4
    embed_batch: int = 16


class WebCfg(_Cfg):
    session_days: int = 30
    https_only_cookies: bool = True


class Secrets(BaseModel):
    database_url: str = "postgresql+psycopg://recorder:recorder@localhost:5432/recorder"
    device_tokens: dict[str, str] = Field(default_factory=dict)  # device_id -> token
    web_password_hash: str = ""
    session_secret: str = ""


class Settings(_Cfg):
    profile: str = ""
    app: AppCfg = AppCfg()
    ingest: IngestCfg = IngestCfg()
    window: WindowCfg = WindowCfg()
    stt: SttCfg = SttCfg()
    segmenter: SegmenterCfg = SegmenterCfg()
    llm: LlmCfg
    embeddings: EmbeddingsCfg = EmbeddingsCfg()
    classification: ClassificationCfg = ClassificationCfg()
    diarization: DiarizationCfg = DiarizationCfg()
    matching: MatchingCfg = MatchingCfg()
    gpu: GpuCfg = GpuCfg()
    worker: WorkerCfg = WorkerCfg()
    web: WebCfg = WebCfg()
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
        path = [p.lower() for p in name[len(ENV_PREFIX):].split("__") if p]
        if not path:
            continue
        node = out
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = yaml.safe_load(raw) if raw != "" else ""
    return out


def parse_device_tokens(raw: str) -> dict[str, str]:
    """"pin-01:tokA,pc-wav:tokB" -> {"pin-01": "tokA", "pc-wav": "tokB"}."""
    tokens: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        device, sep, token = item.partition(":")
        if not sep or not device.strip() or not token.strip():
            raise ValueError(f"DEVICE_TOKENS entry must be device:token, got {item!r}")
        tokens[device.strip()] = token.strip()
    return tokens


def config_dir() -> Path:
    env = os.environ.get("RECORDER_CONFIG_DIR")
    if env:
        return Path(env)
    # repo layout: server/recorder/config.py -> ../../config
    return Path(__file__).resolve().parents[2] / "config"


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
    secrets = Secrets(
        database_url=environ.get("DATABASE_URL", Secrets().database_url),
        device_tokens=parse_device_tokens(environ.get("DEVICE_TOKENS", "")),
        web_password_hash=environ.get("WEB_PASSWORD_HASH", ""),
        session_secret=environ.get("SESSION_SECRET", ""),
    )
    data["secrets"] = secrets.model_dump()
    return Settings.model_validate(data)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
