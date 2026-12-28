"""The last check before the stack is removed, without Docker: it must wait for late reports."""

import threading
import time
from collections.abc import Iterator
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import stack as stack_module
from log_checks import SAMPLE_APP
from stack import COUNTERS, Stack, StackError

from conftest import check_logs_once_quiet

QUIET, LIMIT = 0.4, 2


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
    monkeypatch.setattr(made, "log", lambda *_: "\n".join(lines))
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


def test_the_wait_is_longer_than_a_catcher_retry() -> None:
    """Its 5-second timeout, then its first back-off of at most 1.25 seconds."""
    assert stack_module.QUIET_SECONDS > 5 + 1.25
