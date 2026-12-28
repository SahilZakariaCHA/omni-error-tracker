"""The harness itself, without Docker: it can only ever act on the end-to-end project."""

import os
import stat
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
import stack as stack_module
from stack import (
    PROJECT,
    Container,
    Stack,
    StackError,
    compose_command,
    compose_environment,
)


@pytest.fixture
def unstarted() -> Iterator[Stack]:
    made = Stack.create()
    yield made
    made.remove_run_dir()


def test_every_compose_command_names_the_end_to_end_project_and_file() -> None:
    command = compose_command("down", "-v")

    assert PROJECT == "omni-error-tracker-e2e"
    assert command[:6] == ["docker", "compose", "-p", PROJECT, "-f", str(stack_module.COMPOSE_FILE)]
    assert Path(command[5]).parent.name == "e2e"


def test_compose_settings_in_the_shell_never_reach_the_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "omni-error-tracker")
    monkeypatch.setenv("COMPOSE_FILE", "/somewhere/compose.yaml")

    environment = compose_environment({"E2E_EXAMPLE": "value"})

    assert not [name for name in environment if name.startswith("COMPOSE_")]
    assert environment["E2E_EXAMPLE"] == "value"


def test_a_failed_command_never_shows_its_environment() -> None:
    """pytest prints the arguments of the function that failed."""
    environment = compose_environment({"E2E_EXAMPLE": "a-secret"})

    assert "a-secret" not in repr(environment)
    assert not [name for name in os.environ if name in repr(environment)]


def test_a_link_among_the_old_run_folders_is_left_alone(tmp_path: Path) -> None:
    """Anyone can put one in /tmp. Deleting through it would fail, and stop the run."""
    temp, target = tmp_path / "temp", tmp_path / "target"
    for folder in (temp, target, temp / f"{stack_module.RUN_DIR_PREFIX}old"):
        folder.mkdir()
    link = temp / f"{stack_module.RUN_DIR_PREFIX}link"
    link.symlink_to(target)
    current = SimpleNamespace(run_dir=temp / f"{stack_module.RUN_DIR_PREFIX}current")

    Stack._remove_old_run_dirs(current)

    assert list(temp.iterdir()) == [link]
    assert target.is_dir()


def test_each_run_has_its_own_strong_secrets() -> None:
    first, second = Stack.create(), Stack.create()
    try:
        assert first.secrets.keys() == second.secrets.keys()
        assert len({*first.secrets.values(), *second.secrets.values()}) == 2 * len(first.secrets)
        assert all(len(value) >= 32 for value in first.secrets.values())
        assert not any(value in repr(first) for value in first.secrets.values())
    finally:
        first.remove_run_dir()
        second.remove_run_dir()


def test_private_files_are_only_readable_by_the_person_running_the_tests(unstarted: Stack) -> None:
    unstarted.make_certificates()

    keys = list(unstarted.run_dir.rglob("*.key"))
    assert {path.name for path in keys} == {"postgres.key", "redis.key"}  # the CA's own key is gone
    assert {stat.S_IMODE(path.stat().st_mode) for path in keys} == {0o600}
    assert stat.S_IMODE(unstarted.run_dir.stat().st_mode) == 0o700
    assert unstarted.run_dir.stat().st_uid == os.getuid()


@pytest.mark.parametrize(("user", "expected"), [("", True), ("0", True), ("root", True), ("0:0", True),
                                                ("root:root", True), ("0:10001", True), ("10001:10001", False),
                                                ("10001", False), ("tracker", False)])
def test_root_is_recognised_with_or_without_a_group(user: str, expected: bool) -> None:
    assert Container("id", "receiver", True, user, True, (), ()).is_root is expected


def test_two_redis_connections_of_one_receiver_worker_count_once(
        unstarted: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each worker has four threads, so counting connections would take one worker for two."""
    monkeypatch.setattr(unstarted, "execute", lambda *_: "7\n7\n")
    assert unstarted.receiver_workers_on_redis() == {7}

    monkeypatch.setattr(unstarted, "execute", lambda *_: "7\n8\n7\n")
    assert unstarted.receiver_workers_on_redis() == {7, 8}


def test_an_unreadable_answer_about_the_receivers_workers_is_an_error(
        unstarted: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unstarted, "execute", lambda *_: "Permission denied")

    with pytest.raises(StackError, match="workers"):
        unstarted.receiver_workers_on_redis()


def test_recreating_the_sample_apps_resets_the_lines_tests_declared(
        unstarted: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Their logs start again, so a line declared for the old ones would excuse a real fault."""
    commands: list[tuple[str, ...]] = []
    monkeypatch.setattr(unstarted, "compose", lambda *arguments, **_: commands.append(arguments) or "")
    monkeypatch.setattr(unstarted, "_wait_until_ready", lambda *_: None)
    unstarted.expect_line("sample-web", "a line")

    unstarted.recreate_samples()

    assert not any(unstarted.expected_lines.values())
    [command] = commands
    assert {"--force-recreate", "--no-deps"} <= set(command)
    assert command[-2:] == ("sample-web", "sample-worker")
