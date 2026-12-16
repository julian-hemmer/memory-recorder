from pathlib import Path

import pytest

from relay.config import Config, ConfigError, default_path, load

GOOD = 'server = "http://127.0.0.1:8000"\nrelay_id = "relay-laptop"\npin = "F4:12:FA:01:02:03"\n'


def write(tmp_path: Path, config: str = GOOD, token: str = "s3cret\n", mode: int = 0o600) -> Path:
    path = tmp_path / "relay.toml"
    path.write_text(config)
    token_path = tmp_path / "relay.token"
    token_path.write_text(token)
    token_path.chmod(mode)
    return path


def test_loads_the_config_and_the_token_next_to_it(tmp_path: Path) -> None:
    config = load(write(tmp_path))
    assert config == Config("http://127.0.0.1:8000", "relay-laptop", "F4:12:FA:01:02:03", "s3cret")
    assert "s3cret" not in repr(config)


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604])
def test_refuses_a_token_others_can_read(tmp_path: Path, mode: int) -> None:
    with pytest.raises(ConfigError, match="chmod 600"):
        load(write(tmp_path, mode=mode))


@pytest.mark.parametrize("token", ["", "\n", "two words", "two\nlines", "clé"])
def test_refuses_a_bad_token_without_quoting_it(tmp_path: Path, token: str) -> None:
    with pytest.raises(ConfigError) as exc:
        load(write(tmp_path, token=token))
    assert not token.strip() or token not in str(exc.value)


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (GOOD + 'token = "x"\n', "unknown setting token"),
        (GOOD.replace("server", "sever"), "unknown setting sever"),
        ('server = "http://x"\npin = "F4:12:FA:01:02:03"\n', "relay_id is missing"),
        (GOOD.replace('"relay-laptop"', "3"), "relay_id is missing, or is not a string"),
        (GOOD.replace("http://", ""), "not an http"),
        (GOOD.replace("F4:12", "F4:zz"), "pin must be"),
        (GOOD.replace("relay-laptop", "my relay"), "relay_id must be"),
        ("server = ", "cannot read"),
    ],
)
def test_explains_what_is_wrong(tmp_path: Path, config: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load(write(tmp_path, config))


def test_missing_files(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"relay\.toml does not exist"):
        load(tmp_path / "relay.toml")
    path = write(tmp_path)
    (tmp_path / "relay.token").unlink()
    with pytest.raises(ConfigError, match=r"relay\.token does not exist"):
        load(path)


def test_default_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert default_path() == tmp_path / ".config/memory-recorder/relay.toml"
