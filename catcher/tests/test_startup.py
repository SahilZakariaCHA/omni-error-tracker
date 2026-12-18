"""Settings problems switch the catcher off with one warning, and never stop the app."""

import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from omni_error_catcher import capture
from omni_error_catcher.startup import start, uninstall

GOOD = {
    "OMNI_ERROR_URL": "https://localhost:9",
    "OMNI_ERROR_KEY": "fake-key-123",
    "OMNI_ERROR_ENABLED": "true",
    "OMNI_ERROR_APP": "sample-app",
    "OMNI_ERROR_ENVIRONMENT": "production",
}


@pytest.fixture(autouse=True)
def clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [*GOOD, "OMNI_ERROR_PROJECT_ROOT"]:
        monkeypatch.delenv(name, raising=False)
    uninstall()
    yield
    uninstall()


def own_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "omni_error_catcher"]


def test_starts_with_good_settings(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    for name, value in GOOD.items():
        monkeypatch.setenv(name, value)
    start(SimpleNamespace(BASE_DIR=tmp_path))
    assert capture.is_active()
    assert own_warnings(caplog) == []


@pytest.mark.parametrize("name", sorted(GOOD))
def test_missing_setting_gives_one_warning(
    name: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    for other, value in GOOD.items():
        if other != name:
            monkeypatch.setenv(other, value)
    start(SimpleNamespace(BASE_DIR=tmp_path))
    start(SimpleNamespace(BASE_DIR=tmp_path))
    assert not capture.is_active()
    assert own_warnings(caplog) == [f"Omni error catcher is off: {name} is missing or invalid."]


def test_key_value_is_never_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for name, value in GOOD.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("OMNI_ERROR_KEY", "secret value")
    start(SimpleNamespace())
    assert "secret" not in caplog.text


def test_explicitly_off_is_silent(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("OMNI_ERROR_ENABLED", "false")
    start(SimpleNamespace())
    assert not capture.is_active()
    assert own_warnings(caplog) == []


@pytest.mark.parametrize("base_dir", [None, "/", "relative"])
def test_missing_project_root_warns_but_starts(
    base_dir: str | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for name, value in GOOD.items():
        monkeypatch.setenv(name, value)
    start(SimpleNamespace(BASE_DIR=base_dir) if base_dir else SimpleNamespace())
    assert capture.is_active()
    assert len(own_warnings(caplog)) == 1
    assert "OMNI_ERROR_PROJECT_ROOT" in own_warnings(caplog)[0]


def test_project_root_setting_wins_over_base_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omni_error_catcher import startup

    asked: list[str | None] = []
    real = startup.find_roots
    monkeypatch.setattr(startup, "find_roots", lambda root: asked.append(root) or real(root))
    for name, value in GOOD.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("OMNI_ERROR_PROJECT_ROOT", str(tmp_path))
    start(SimpleNamespace(BASE_DIR="/elsewhere"))
    assert asked == [str(tmp_path)]


def test_second_start_keeps_the_running_catcher(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    for name, value in GOOD.items():
        monkeypatch.setenv(name, value)
    start(SimpleNamespace(BASE_DIR=tmp_path))
    running = capture._sender
    start(SimpleNamespace(BASE_DIR=tmp_path))
    assert capture._sender is running
    assert own_warnings(caplog) == []


def test_unexpected_failure_is_contained(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def explode(*_args: object) -> None:
        raise RuntimeError("Jane Testpatient")

    for name, value in GOOD.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("omni_error_catcher.startup.find_roots", explode)
    start(SimpleNamespace())
    start(SimpleNamespace())
    assert not capture.is_active()
    assert "Jane" not in caplog.text
    assert own_warnings(caplog) == ["Omni error catcher is off: it could not start."]


def test_log_handler_level_is_error() -> None:
    from omni_error_catcher.log_handler import CatcherHandler

    assert CatcherHandler().level == logging.ERROR


def test_settings_that_fail_oddly_are_contained(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def explode(_env: object) -> None:
        raise OSError("Jane Testpatient")

    monkeypatch.setattr("omni_error_catcher.startup.load_config", explode)
    start(SimpleNamespace())
    assert not capture.is_active()
    assert own_warnings(caplog) == ["Omni error catcher is off: it could not start."]


def test_broken_package_never_stops_django_booting(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """As if the shipped contract files were missing or corrupt."""
    from django.apps import apps

    monkeypatch.setitem(sys.modules, "omni_error_catcher.startup", None)
    apps.get_app_config("omni_error_catcher").ready()
    assert own_warnings(caplog) == ["Omni error catcher is off: it could not start."]
