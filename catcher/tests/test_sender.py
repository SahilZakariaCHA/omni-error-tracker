"""Retry, pause, queue and shutdown rules, with a scripted transport and no real waiting."""

import io
import logging
import os
import threading
import time
from collections.abc import Callable

import pytest
from mock_receiver import wait_until
from omni_error_catcher.capture import SHUTDOWN_FLUSH_SECONDS
from omni_error_catcher.sender import DROP_WARNING_SECONDS, QUEUE_LIMIT, Sender
from omni_error_catcher.transport import Answer

ITEM = b"{}"


class FakeTransport:
    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.sent: list[bytes] = []
        self.gate = threading.Event()
        self.gate.set()

    def send(self, body: bytes) -> Answer:
        self.sent.append(body)
        self.gate.wait(10)
        return self.answers.pop(0) if self.answers else Answer(202)

    def close(self) -> None:
        pass


class Waits:
    """Stands in for waiting. Records each delay and returns at once."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, closing: threading.Event, delay: float) -> bool:
        self.delays.append(delay)
        return closing.is_set()


def make(
    transport: FakeTransport,
    wait: Callable[[threading.Event, float], bool] = threading.Event.wait,
    clock: Callable[[], float] = lambda: 0.0,
    encode: Callable[[bytes], bytes | None] = lambda item: item,
) -> Sender:
    return Sender(encode, lambda: transport, wait=wait, clock=clock, jitter=lambda: 1.0)


def run(*answers: Answer, items: int = 1) -> tuple[FakeTransport, Waits]:
    transport, waits = FakeTransport(*answers), Waits()
    sender = make(transport, wait=waits)
    for _ in range(items):
        assert sender.submit(ITEM)
    assert sender.flush(5)
    return transport, waits


DOWN = Answer(None)


@pytest.mark.parametrize(
    ("answers", "attempts", "delays"),
    [
        ([Answer(202)], 1, []),
        ([Answer(400)], 1, []),
        ([Answer(413)], 1, []),
        ([Answer(404)], 1, []),
        ([Answer(302)], 1, []),
        ([Answer(200)], 1, []),
        ([Answer(401)], 1, [300]),
        ([Answer(503), Answer(202)], 2, [1]),
        ([Answer(500), Answer(500), Answer(202)], 3, [1, 4]),
        ([DOWN] * 3, 3, [1, 4]),
        ([Answer(429, "7"), Answer(202)], 2, [7]),
        ([Answer(429, "7"), DOWN, Answer(202)], 3, [7, 4]),
        ([Answer(None, final=True)], 1, []),
    ],
)
def test_contract_reactions(answers: list[Answer], attempts: int, delays: list[float]) -> None:
    transport, waits = FakeTransport(*answers), Waits()
    sender = make(transport, wait=waits)
    sender.submit(ITEM)
    wait_until(lambda: len(transport.sent) == attempts and waits.delays == delays)
    assert sender.flush(5)
    assert len(transport.sent) == attempts


def test_third_429_drops_the_report_but_still_holds_back_the_next() -> None:
    transport, waits = FakeTransport(*[Answer(429, "5")] * 3), Waits()
    sender = make(transport, wait=waits)
    sender.submit(b"first")
    sender.submit(b"second")
    wait_until(lambda: len(transport.sent) == 4)
    assert transport.sent == [b"first"] * 3 + [b"second"]
    assert waits.delays == [5, 5, 5]


@pytest.mark.parametrize(
    ("header", "delay"),
    [("0", 1), ("1", 1), ("60", 60), ("999", 60), (None, 60), ("soon", 60), ("-5", 60), ("²", 60)],
)
def test_retry_after_is_limited(header: str | None, delay: int) -> None:
    transport, waits = FakeTransport(Answer(429, header)), Waits()
    sender = make(transport, wait=waits)
    sender.submit(ITEM)
    wait_until(lambda: len(transport.sent) == 2)
    assert waits.delays == [delay]


def test_401_warns_once_per_pause(caplog: pytest.LogCaptureFixture) -> None:
    transport, waits = FakeTransport(Answer(401)), Waits()
    sender = make(transport, wait=waits)
    for _ in range(3):
        sender.submit(ITEM)
    wait_until(lambda: len(transport.sent) == 3)
    assert waits.delays == [300]
    assert sender.flush(5)
    assert [r.args for r in caplog.records] == [(300,)]


def test_full_queue_drops_without_blocking() -> None:
    transport = FakeTransport()
    transport.gate.clear()
    sender = make(transport)
    accepted = [sender.submit(ITEM) for _ in range(QUEUE_LIMIT * 2)]
    assert accepted[:QUEUE_LIMIT] == [True] * QUEUE_LIMIT
    assert accepted[-1] is False
    assert not sender.has_room()
    transport.gate.set()
    assert sender.flush(5)


def test_dropped_reports_are_counted_in_one_warning(caplog: pytest.LogCaptureFixture) -> None:
    now = [0.0]
    transport = FakeTransport(*[Answer(400)] * 3)
    sender = make(transport, wait=Waits(), clock=lambda: now[0])
    for count in (1, 2):
        sender.submit(ITEM)
        assert sender.flush(5)
        assert len(transport.sent) == count
    now[0] = DROP_WARNING_SECONDS
    sender.submit(ITEM)
    assert sender.flush(5)
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    assert "dropped 1 " in messages[0] and "400" in messages[0]
    assert "dropped 2 " in messages[1]


def test_a_failing_encoder_loses_one_report_only(caplog: pytest.LogCaptureFixture) -> None:
    def encode(item: bytes) -> bytes | None:
        if item == b"bad":
            raise ValueError("Jane Testpatient")
        return None if item == b"too big" else item

    transport = FakeTransport()
    sender = make(transport, encode=encode)
    for item in (b"bad", b"too big", b"good"):
        sender.submit(item)
    assert sender.flush(5)
    assert transport.sent == [b"good"]
    assert "Jane" not in caplog.text


def test_flush_waits_for_queued_reports() -> None:
    transport, _ = run(items=20)
    assert len(transport.sent) == 20


def test_flush_gives_up_after_its_limit() -> None:
    transport = FakeTransport()
    transport.gate.clear()
    sender = make(transport)
    sender.submit(ITEM)
    assert sender.flush(0.05) is False
    transport.gate.set()
    assert sender.flush(5)


@pytest.mark.parametrize("answer", [Answer(401), Answer(429, "60"), DOWN])
def test_flush_does_not_sit_through_a_wait(answer: Answer) -> None:
    transport = FakeTransport(answer)
    sender = make(transport)
    sender.submit(ITEM)
    sender.submit(ITEM)
    wait_until(lambda: len(transport.sent) == 1)
    assert sender.flush(5)
    assert len(transport.sent) == 1


def test_flush_without_any_reports_does_not_start_a_thread() -> None:
    before = threading.active_count()
    assert make(FakeTransport()).flush(5)
    assert threading.active_count() == before


def test_thread_that_cannot_start_is_tolerated(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    transport = FakeTransport()
    sender = make(transport)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refuse)
        assert sender.submit(ITEM)
    sender.submit(ITEM)
    assert sender.flush(5)
    assert len(transport.sent) == 2


def test_logging_from_the_sender_thread_is_recognised() -> None:
    seen: list[bool] = []
    sender = make(FakeTransport(), encode=lambda item: seen.append(sender.is_sending()) or item)
    sender.submit(ITEM)
    assert sender.flush(5)
    assert seen == [True]
    assert sender.is_sending() is False


def test_own_warnings_go_to_one_logger(caplog: pytest.LogCaptureFixture) -> None:
    run(Answer(400))
    assert {r.name for r in caplog.records} == {"omni_error_catcher"}
    assert {r.levelno for r in caplog.records} == {logging.WARNING}


def test_shutdown_during_a_401_pause_is_not_counted_as_a_drop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport = FakeTransport(Answer(401))
    sender = make(transport)
    sender.submit(ITEM)
    wait_until(lambda: len(transport.sent) == 1)
    assert sender.flush(5)
    assert [r.args for r in caplog.records] == [(300,)]


def test_start_runs_the_thread_before_any_report() -> None:
    sender = make(FakeTransport())
    sender.start()
    assert sender._state.thread is not None and sender._state.thread.is_alive()
    assert sender.flush(5)


def test_flush_is_final() -> None:
    """After a flush, failed reports are not retried: the process is about to exit."""
    transport, waits = FakeTransport(DOWN, DOWN), Waits()
    sender = make(transport, wait=waits)
    assert sender.flush(5)
    sender.submit(ITEM)
    assert sender.flush(5)
    assert len(transport.sent) == 1


# At shutdown: reports still waiting when the flush runs out of time.

UNSENT = "Omni error catcher: %d report(s) not sent before shutdown."


def stuck(items: int) -> tuple[FakeTransport, Sender]:
    """A sender whose first report never gets an answer, with the rest queued behind it."""
    transport = FakeTransport()
    transport.gate.clear()
    sender = make(transport)
    for _ in range(items):
        assert sender.submit(ITEM)
    wait_until(lambda: len(transport.sent) == 1)
    return transport, sender


def test_reports_waiting_when_the_flush_runs_out_are_counted_in_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport, sender = stuck(3)
    assert sender.flush(0.05) is False
    # The one being sent, and the two behind it.
    assert [(r.name, r.levelno, r.msg, r.args) for r in caplog.records] == [
        ("omni_error_catcher", logging.WARNING, UNSENT, (3,))
    ]
    transport.gate.set()


def test_a_second_flush_does_not_warn_again(caplog: pytest.LogCaptureFixture) -> None:
    """Celery's main process flushes on its shutdown signal and again through atexit."""
    transport, sender = stuck(2)
    assert sender.flush(0.05) is False
    assert sender.flush(0.05) is False
    transport.answers = [Answer(400)] * 2
    transport.gate.set()
    assert sender.flush(5)
    assert [r.msg for r in caplog.records] == [UNSENT]


def test_only_reports_still_waiting_are_counted(caplog: pytest.LogCaptureFixture) -> None:
    """Not one that was sent, nor one that already had its own warning."""
    transport = FakeTransport(Answer(202), Answer(400))
    sender = make(transport)
    sender.submit(ITEM)
    sender.submit(ITEM)
    wait_until(lambda: len(caplog.records) == 1)
    transport.gate.clear()
    sender.submit(ITEM)
    assert sender.flush(0.05) is False
    assert [r.args for r in caplog.records] == [(1, 400), (1,)]
    transport.gate.set()


def test_a_clean_shutdown_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    run(items=5)
    assert make(FakeTransport()).flush(5)
    assert caplog.records == []


def test_the_warning_fits_inside_the_shutdown_limit(caplog: pytest.LogCaptureFixture) -> None:
    transport, sender = stuck(1)
    started = time.monotonic()
    assert sender.flush(SHUTDOWN_FLUSH_SECONDS) is False
    assert time.monotonic() - started <= SHUTDOWN_FLUSH_SECONDS
    assert len(caplog.records) == 1
    transport.gate.set()


class BrokenHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        raise ValueError("closed")


def closed_handler() -> logging.Handler:
    stream = io.StringIO()
    stream.close()
    return logging.StreamHandler(stream)


@pytest.mark.parametrize("new_handler", [BrokenHandler, closed_handler])
def test_logging_that_is_closed_or_broken_never_stops_shutdown(
    new_handler: Callable[[], logging.Handler],
) -> None:
    logger, handler = logging.getLogger("omni_error_catcher"), new_handler()
    transport, sender = stuck(1)
    logger.addHandler(handler)
    try:
        assert sender.flush(0.05) is False
    finally:
        logger.removeHandler(handler)
        transport.gate.set()


def test_reports_are_counted_when_no_thread_could_start(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(_thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    sender = make(FakeTransport())
    sender.submit(ITEM)
    sender.submit(ITEM)
    assert sender.flush(0.05) is False
    assert [r.args for r in caplog.records] == [(2,)]


@pytest.mark.filterwarnings("ignore:.*fork.*:DeprecationWarning")
def test_a_forked_process_counts_only_its_own_reports(caplog: pytest.LogCaptureFixture) -> None:
    transport, sender = stuck(3)
    pid = os.fork()
    if pid == 0:
        try:
            caplog.clear()
            sender.submit(ITEM)
            sender.flush(0.05)
            os._exit(0 if [r.args for r in caplog.records] == [(1,)] else 1)
        finally:
            os._exit(2)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
    assert sender.flush(0.05) is False
    assert [r.args for r in caplog.records] == [(3,)]
    transport.gate.set()


@pytest.mark.parametrize(
    ("answer", "lost"), [(DOWN, 3), (Answer(503), 3), (Answer(429, "60"), 3), (Answer(401), 2)]
)
def test_reports_abandoned_during_the_flush_are_counted_too(
    answer: Answer, lost: int, caplog: pytest.LogCaptureFixture
) -> None:
    """Even if a warning about drops came less than 5 minutes ago. A refused key has its own."""
    transport = FakeTransport(Answer(400), answer)
    sender = make(transport)
    sender.submit(ITEM)
    wait_until(lambda: len(caplog.records) == 1)
    for _ in range(3):
        sender.submit(ITEM)
    wait_until(lambda: len(transport.sent) == 2)
    assert sender.flush(5)
    assert [r.args for r in caplog.records if r.msg == UNSENT] == [(lost,)]
    assert len(transport.sent) == 2


def test_a_report_queued_behind_the_flush_is_counted(caplog: pytest.LogCaptureFixture) -> None:
    """Another thread's, queued after flush() began. Nothing waits for it."""
    late, held = [ITEM], threading.Event()

    def encode(item: bytes) -> bytes:
        if late:
            wait_until(lambda: sender._state.queue.qsize() == 1)  # flush() has queued its marker
            sender.submit(late.pop())
        else:
            assert held.wait(10)
        return item

    sender = make(FakeTransport(), encode=encode)
    sender.submit(ITEM)
    assert sender.flush(5)
    assert [r.args for r in caplog.records] == [(1,)]
    held.set()


def test_a_flush_that_lost_nothing_does_not_silence_the_next(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport = FakeTransport(Answer(401))
    sender = make(transport)
    sender.submit(ITEM)
    wait_until(lambda: len(caplog.records) == 1)
    assert sender.flush(5)
    transport.gate.clear()
    sender.submit(ITEM)
    sender.submit(ITEM)
    assert sender.flush(0.05) is False
    assert [r.args for r in caplog.records] == [(300,), (2,)]
    transport.gate.set()
