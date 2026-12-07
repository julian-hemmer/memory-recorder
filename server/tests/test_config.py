import pytest

from recorder.config import config_dir, env_overrides, load_settings, parse_device_tokens


def test_base_and_profiles_load():
    base = load_settings({}, config_dir())
    assert base.stt.language == "fr"
    assert base.classification.drop_personal is False
    gpu = load_settings({"RECORDER_PROFILE": "home-gpu"}, config_dir())
    assert gpu.stt.device == "cuda" and gpu.gpu.handoff is True
    assert gpu.llm.classify.model == base.llm.classify.model  # untouched keys come from base


def test_env_overrides_win():
    s = load_settings({"RECORDER_PROFILE": "laptop-cpu", "RECORDER__STT__MODEL": "small",
                       "RECORDER__LLM__CLASSIFY__TEMPERATURE": "0.3"}, config_dir())
    assert s.stt.model == "small" and s.llm.classify.temperature == 0.3
    assert env_overrides({"RECORDER__A__B": "true", "OTHER": "x"}) == {"a": {"b": True}}


def test_unknown_profile_fails():
    with pytest.raises(FileNotFoundError):
        load_settings({"RECORDER_PROFILE": "nope"}, config_dir())


def test_device_tokens():
    assert parse_device_tokens("pc-wav:a, pin-01:b") == {"pc-wav": "a", "pin-01": "b"}
    with pytest.raises(ValueError):
        parse_device_tokens("broken")
