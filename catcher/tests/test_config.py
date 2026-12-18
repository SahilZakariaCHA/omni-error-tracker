from pathlib import Path

import pytest
from omni_error_catcher.config import ConfigError, load_config

GOOD = {
    "OMNI_ERROR_URL": "https://errors.example.com",
    "OMNI_ERROR_KEY": "fake-key-123",
    "OMNI_ERROR_ENABLED": "true",
    "OMNI_ERROR_APP": "sample-app",
    "OMNI_ERROR_ENVIRONMENT": "production",
}


def test_reads_all_settings() -> None:
    config = load_config(GOOD)
    assert config is not None
    assert (config.host, config.port, config.use_tls) == ("errors.example.com", 443, True)
    assert (config.app, config.environment) == ("sample-app", "production")
    assert config.key == "fake-key-123"
    assert config.project_root is None


def test_key_is_not_in_the_repr() -> None:
    assert "fake-key-123" not in repr(load_config(GOOD))


@pytest.mark.parametrize("value", ["false", "0", "no", "off", " FALSE "])
def test_explicit_off_is_silent_even_with_nothing_else_set(value: str) -> None:
    assert load_config({"OMNI_ERROR_ENABLED": value}) is None


@pytest.mark.parametrize("name", sorted(GOOD))
@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_setting_is_named(name: str, value: str | None) -> None:
    env = {k: v for k, v in GOOD.items() if k != name}
    if value is not None:
        env = {**env, name: value}
    with pytest.raises(ConfigError) as caught:
        load_config(env)
    assert caught.value.variable == name


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OMNI_ERROR_ENABLED", "maybe"),
        ("OMNI_ERROR_APP", "Sample App"),
        ("OMNI_ERROR_APP", "a" * 65),
        ("OMNI_ERROR_ENVIRONMENT", "prod"),
        ("OMNI_ERROR_KEY", "two words"),
        ("OMNI_ERROR_KEY", "line\r\nX-Injected: 1"),
        ("OMNI_ERROR_KEY", "clé"),
        ("OMNI_ERROR_KEY", "k" * 257),
        ("OMNI_ERROR_URL", "errors.example.com"),
        ("OMNI_ERROR_URL", "ftp://errors.example.com"),
        ("OMNI_ERROR_URL", "http://errors.example.com"),
        ("OMNI_ERROR_URL", "https://"),
        ("OMNI_ERROR_URL", "https://user:secret@errors.example.com"),
        ("OMNI_ERROR_URL", "https://errors.example.com/some/path"),
        ("OMNI_ERROR_URL", "https://errors.example.com/?a=1"),
        ("OMNI_ERROR_URL", "https://errors.example.com/#a"),
        ("OMNI_ERROR_URL", "https://errors.example.com:99999"),
        ("OMNI_ERROR_URL", "https://errors example.com"),
        ("OMNI_ERROR_PROJECT_ROOT", "relative/folder"),
        ("OMNI_ERROR_PROJECT_ROOT", "/"),
        ("OMNI_ERROR_PROJECT_ROOT", "/home"),
        ("OMNI_ERROR_PROJECT_ROOT", "/home/"),
        ("OMNI_ERROR_PROJECT_ROOT", "/Users"),
        ("OMNI_ERROR_PROJECT_ROOT", "/root"),
        ("OMNI_ERROR_PROJECT_ROOT", "/var/home"),
        ("OMNI_ERROR_PROJECT_ROOT", "/usr/home"),
        ("OMNI_ERROR_PROJECT_ROOT", "/mnt"),
        ("OMNI_ERROR_PROJECT_ROOT", "/mnt/c"),
        ("OMNI_ERROR_PROJECT_ROOT", "/mnt/D/"),
        ("OMNI_ERROR_PROJECT_ROOT", "/mnt/c/Users"),
        # Case-insensitive filesystems: WSL's Windows drives and macOS.
        ("OMNI_ERROR_PROJECT_ROOT", "/HOME"),
        ("OMNI_ERROR_PROJECT_ROOT", "/users"),
        ("OMNI_ERROR_PROJECT_ROOT", "/mnt/C/USERS"),
        ("OMNI_ERROR_PROJECT_ROOT", "/mnt/c/users"),
        # Any folder named home or Users holds home folders, wherever it is.
        ("OMNI_ERROR_PROJECT_ROOT", "/Volumes/Data/Users"),
        ("OMNI_ERROR_PROJECT_ROOT", "/System/Volumes/Data/Users"),
        ("OMNI_ERROR_PROJECT_ROOT", "/mnt/host/c/Users"),
        ("OMNI_ERROR_PROJECT_ROOT", "/c/Users"),
        ("OMNI_ERROR_PROJECT_ROOT", "/export/home"),
        # Spellings that normalise to a refused folder.
        ("OMNI_ERROR_PROJECT_ROOT", "//home"),
        ("OMNI_ERROR_PROJECT_ROOT", "/home/jane/.."),
        ("OMNI_ERROR_PROJECT_ROOT", "/home/./"),
    ],
)
def test_invalid_setting_is_named_but_its_value_is_not(name: str, value: str) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config({**GOOD, name: value})
    assert caught.value.variable == name
    assert name in str(caught.value)
    assert value not in str(caught.value).replace(name, "")
    assert caught.value.__cause__ is None


def test_plain_http_is_allowed_in_development_only() -> None:
    env = {**GOOD, "OMNI_ERROR_URL": "http://receiver:8000/"}
    with pytest.raises(ConfigError):
        load_config({**env, "OMNI_ERROR_ENVIRONMENT": "staging"})
    config = load_config({**env, "OMNI_ERROR_ENVIRONMENT": "development"})
    assert config is not None
    assert (config.host, config.port, config.use_tls) == ("receiver", 8000, False)


@pytest.mark.parametrize(
    "root",
    [
        # A single user's folder: it is stripped from every path, so the name never shows.
        "/home/jane",
        "/home/app",
        "/Users/jane",
        "/mnt/c/Users/jane",
        "/var/home/jane",
        "/Volumes/Data/Users/jane",
        "/mnt/c/users/jane",
        # Deployment folders, including ones under /mnt that aren't Windows drives.
        "/mnt/app",
        "/mnt/efs",
        "/mnt/c/projects",
        "/home/jane/app",
        "/root/app",
        "/srv/app",
        "/app",
    ],
)
def test_usable_project_roots(root: str) -> None:
    config = load_config({**GOOD, "OMNI_ERROR_PROJECT_ROOT": root})
    assert config is not None
    assert config.project_root == root


def test_project_root_is_optional(tmp_path: Path) -> None:
    config = load_config({**GOOD, "OMNI_ERROR_PROJECT_ROOT": str(tmp_path)})
    assert config is not None
    assert config.project_root == str(tmp_path)
