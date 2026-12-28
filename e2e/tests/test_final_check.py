"""The last check before the stack is removed, without Docker: it must wait for late reports."""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import stack as stack_module
from log_checks import SAMPLE_APP
from omni_error_catcher import sender, transport
from scan import Finding
from stack import COUNTERS, Stack, StackError

import conftest
from conftest import check_logs_once_quiet

QUIET, LIMIT = 0.4, 2
QUIET_APP = "INFO celery.app.trace -"


def line(status: int) -> str:
    return (f"{datetime.now(UTC).isoformat()} report status={status} code=- key_id=1 app={SAMPLE_APP} "
            "latency_ms=4 request_id=r-1")


@pytest.fixture
def lines() -> list[str]:
    return [line(202)]


@pytest.fixture
def unstarted(monkeypatch: pytest.MonkeyPatch, lines: list[str]) -> Iterator[Stack]:
    made = Stack.create()
    monkeypatch.setattr(stack_module, "QUIET_SECONDS", QUIET, raising=False)
    monkeypatch.setattr(stack_module, "QUIET_LIMIT_SECONDS", LIMIT, raising=False)
    monkeypatch.setattr(made, "log", lambda service, *_: "\n".join(lines) if service == "receiver" else QUIET_APP)
    counters = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: (0,) * len(COUNTERS)))
    monkeypatch.setattr(made, "admin", lambda: nullcontext(counters))
    yield made
    made.remove_run_dir()


def test_a_quiet_clean_log_passes(unstarted: Stack) -> None:
    check_logs_once_quiet(unstarted)


def test_a_report_refused_just_after_the_last_test_is_found(unstarted: Stack, lines: list[str]) -> None:
    late = threading.Timer(QUIET / 2, lambda: lines.append(line(503)))
    late.start()

    with pytest.raises(pytest.fail.Exception, match="503"):
        check_logs_once_quiet(unstarted)
    late.join()


def test_each_late_report_starts_the_wait_again(unstarted: Stack, lines: list[str]) -> None:
    """The second one comes after the first wait would have ended."""
    late = [threading.Timer(QUIET * 0.7, lambda: lines.append(line(202))),
            threading.Timer(QUIET * 1.4, lambda: lines.append(line(503)))]
    for timer in late:
        timer.start()

    with pytest.raises(pytest.fail.Exception, match="503"):
        check_logs_once_quiet(unstarted)
    for timer in late:
        timer.join()


def test_a_log_that_never_goes_quiet_is_an_error_not_a_pass(
        unstarted: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unstarted, "log", lambda *_: "\n".join([line(202)] * (int(time.monotonic() * 20) % 1000 + 1)))

    with pytest.raises(StackError, match="quiet"):
        check_logs_once_quiet(unstarted)


def test_the_wait_is_longer_than_any_gap_between_a_catchers_attempts() -> None:
    """A timeout, then its longest back-off with the most jitter it adds (a quarter)."""
    assert stack_module.QUIET_SECONDS > transport.TIMEOUT_SECONDS + max(sender._BACKOFF_SECONDS) * 1.25


def test_fake_phi_left_by_any_test_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The clean scan's own module runs early, so later tests' traffic is scanned here."""
    monkeypatch.setattr(conftest, "findings_now", lambda _: [Finding("table events", "a label")])

    with pytest.raises(pytest.fail.Exception, match="table events: a label"):
        conftest.check_nothing_leaked(SimpleNamespace())


def test_the_stack_is_removed_only_after_the_last_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real `stack` fixture's own code, so leaving out the wait is noticed."""
    done: list[str] = []

    def step(name: str) -> Callable[[], list]:
        return lambda: done.append(name) or []

    steps = ("start", "wait_until_quiet", "log_problems", "scan", "finish")
    monkeypatch.setattr(conftest, "findings_now", lambda running: running.scan())
    monkeypatch.setattr(Stack, "create", lambda: SimpleNamespace(**{name: step(name) for name in steps}))
    fixture = conftest.stack.__wrapped__()

    next(fixture)
    assert done == ["start"]
    assert next(fixture, "over") == "over"

    assert done == list(steps)


def test_the_last_scan_runs_even_if_the_last_log_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """The containers are removed next, so a leak would leave no trace."""
    done: list[str] = []
    running = SimpleNamespace(start=lambda: None, wait_until_quiet=lambda: None, log_problems=lambda: ["a fault"],
                              finish=lambda: done.append("finish"))
    monkeypatch.setattr(conftest, "findings_now", lambda _: done.append("scan") or [])
    monkeypatch.setattr(Stack, "create", lambda: running)
    fixture = conftest.stack.__wrapped__()

    next(fixture)
    with pytest.raises(pytest.fail.Exception, match="a fault"):
        next(fixture)

    assert done == ["scan", "finish"]
