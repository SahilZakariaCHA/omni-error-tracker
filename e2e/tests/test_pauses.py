"""The one way to pause the receiver, and the one way to stop it, without Docker: `docker` is replaced by a recorder."""

import runpy
import threading
import time
from collections.abc import Iterator
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import stack as stack_module
from log_checks import SAMPLE_APP
from stack import CONTRACT, COUNTERS, PAUSE_LIMIT_SECONDS, Container, Stack, StackError

RECEIVER = Container("receiver-id", "receiver", True, "10001", True, (), ())
BAD, GOOD = (400, "invalid_json"), (202, "-")
QUIET_APP = "INFO celery.app.trace -"


def now() -> datetime:
    return datetime.now(UTC)


class Docker:
    """Records what is run. Just before a pause and just after it, the receiver "logs" a line."""

    def __init__(self, before: tuple[int, str] = GOOD, after: tuple[int, str] = GOOD) -> None:
        self.commands: list[tuple[str, ...]] = []
        self.lines: list[str] = []
        self.unpaused = threading.Event()
        self._before, self._after = before, after

    def log(self, status: int, code: str) -> None:
        self.lines.append(f"{now().isoformat()} report status={status} code={code} key_id=1 app={SAMPLE_APP} "
                          "latency_ms=4 request_id=r-1")

    def run(self, command: list[str], **_: object) -> str:
        self.commands.append(tuple(command))
        if command[1] == "pause":
            self.log(*self._before)  # logged before the pause has taken hold
            time.sleep(0.001)
        if command[1] == "unpause":
            time.sleep(0.001)
            self.log(*self._after)  # logged as soon as the receiver runs again
            self.unpaused.set()
        return ""


@pytest.fixture
def unstarted(monkeypatch: pytest.MonkeyPatch) -> Iterator[Stack]:
    made = Stack.create()
    monkeypatch.setattr(made, "containers", lambda: [RECEIVER])
    counters = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: (0,) * len(COUNTERS)))
    monkeypatch.setattr(made, "admin", lambda: nullcontext(counters))
    yield made
    made.remove_run_dir()


def use(docker: Docker, stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stack_module, "_run", docker.run)
    monkeypatch.setattr(stack, "log",
                        lambda service, *_: "\n".join(docker.lines) if service == "receiver" else QUIET_APP)


def test_the_limit_is_well_below_gunicorns_worker_timeout() -> None:
    timeout = runpy.run_path(str(CONTRACT.parent.parent / "tracker/gunicorn.conf.py"))["timeout"]

    assert PAUSE_LIMIT_SECONDS == 20
    assert PAUSE_LIMIT_SECONDS + 5 <= timeout


def test_a_pause_ends_with_its_block_even_if_that_fails(unstarted: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = Docker()
    use(docker, unstarted, monkeypatch)

    with pytest.raises(ZeroDivisionError), unstarted.receiver_paused():
        raise ZeroDivisionError

    assert docker.commands == [("docker", "pause", "receiver-id"), ("docker", "unpause", "receiver-id")]


def test_a_stuck_test_is_unpaused_by_the_timer_and_then_fails(
        unstarted: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = Docker()
    use(docker, unstarted, monkeypatch)
    monkeypatch.setattr(stack_module, "PAUSE_LIMIT_SECONDS", 0.1)

    with pytest.raises(StackError, match="longer than"), unstarted.receiver_paused():
        assert docker.unpaused.wait(5)  # stuck: only the timer can end this

    assert [command[1] for command in docker.commands] == ["pause", "unpause"]


def test_a_pause_that_fails_to_start_is_still_undone(unstarted: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = Docker()
    use(docker, unstarted, monkeypatch)

    def refuse(command: list[str], **options: object) -> str:
        docker.run(command, **options)
        if command[1] == "pause":
            raise StackError("no answer from Docker")
        return ""

    monkeypatch.setattr(stack_module, "_run", refuse)
    with pytest.raises(StackError, match="no answer"), unstarted.receiver_paused():
        pytest.fail("the block must not run")

    assert [command[1] for command in docker.commands] == ["pause", "unpause"]


@pytest.mark.parametrize(("before", "after", "found"), [(GOOD, GOOD, 0), (BAD, GOOD, 1), (GOOD, BAD, 1), (BAD, BAD, 2)])
def test_a_bad_line_just_before_or_after_a_pause_is_still_found(
        unstarted: Stack, monkeypatch: pytest.MonkeyPatch, before: tuple[int, str], after: tuple[int, str],
        found: int) -> None:
    """Through the real helper and the real check, with the bad line as close as it can be."""
    docker = Docker(before, after)
    use(docker, unstarted, monkeypatch)

    with unstarted.receiver_paused():
        docker.log(*BAD)  # the only line that may be skipped

    assert len(unstarted.log_problems()) == found


def test_a_stopped_receiver_is_started_again_even_if_the_block_fails(
        unstarted: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[tuple[str, ...]] = []
    monkeypatch.setattr(unstarted, "compose", lambda *arguments: done.append(arguments))
    monkeypatch.setattr(unstarted, "_wait_until_ready", lambda service, _: done.append(("ready", service)))

    with pytest.raises(ZeroDivisionError), unstarted.receiver_stopped():
        assert done == [("stop", "receiver")]
        raise ZeroDivisionError

    assert done[1:] == [("start", "receiver"), ("ready", "receiver")]
