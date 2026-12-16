from pathlib import Path

import pytest

from recorder.config import env_overrides, load_settings, parse_relay_tokens

CONFIG = Path(__file__).resolve().parents[1] / "config"


def test_base_config_loads() -> None:
    settings = load_settings(environ={}, cfg_dir=CONFIG)
    assert settings.app.language == "fr"
    assert settings.stt.device == "cpu"
    assert "Amara.org" in settings.stt.hallucination_blocklist


@pytest.mark.parametrize("profile", ["laptop-cpu", "home-gpu"])
def test_profiles_load(profile: str) -> None:
    settings = load_settings(environ={"RECORDER_PROFILE": profile}, cfg_dir=CONFIG)
    assert settings.profile == profile


def test_home_gpu_uses_cuda_and_handoff() -> None:
    settings = load_settings(environ={"RECORDER_PROFILE": "home-gpu"}, cfg_dir=CONFIG)
    assert settings.stt.device == settings.diarization.device == "cuda"
    assert settings.gpu.handoff is True


def test_env_overrides_win() -> None:
    env = {"RECORDER_PROFILE": "home-gpu", "RECORDER__STT__MODEL": "small", "RECORDER__GPU__HANDOFF": "false"}
    settings = load_settings(environ=env, cfg_dir=CONFIG)
    assert settings.stt.model == "small"
    assert settings.gpu.handoff is False
    assert env_overrides({"OTHER": "x"}) == {}


def test_vocabulary_from_the_environment() -> None:
    settings = load_settings(environ={"RECORDER__STT__VOCABULARY": "[EIP, claqué au sol]"}, cfg_dir=CONFIG)
    assert settings.stt.vocabulary == ["EIP", "claqué au sol"]


def test_unknown_profile() -> None:
    with pytest.raises(FileNotFoundError):
        load_settings(environ={"RECORDER_PROFILE": "nope"}, cfg_dir=CONFIG)


def test_unknown_key_is_rejected() -> None:
    with pytest.raises(ValueError, match="modle"):
        load_settings(environ={"RECORDER__STT__MODLE": "small"}, cfg_dir=CONFIG)


def test_relay_tokens() -> None:
    assert parse_relay_tokens("relay-laptop:a, relay-phone:b") == {"relay-laptop": "a", "relay-phone": "b"}
    assert parse_relay_tokens("") == {}
    with pytest.raises(ValueError, match="relay-id:token"):
        parse_relay_tokens("missing-token")


def test_secrets_only_from_env() -> None:
    settings = load_settings(environ={"RELAY_TOKENS": "r:t", "DATABASE_URL": "postgresql://x"}, cfg_dir=CONFIG)
    assert settings.secrets.relay_tokens == {"r": "t"}
    assert settings.secrets.database_url == "postgresql://x"
