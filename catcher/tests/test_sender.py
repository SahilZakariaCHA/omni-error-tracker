"""Retry, pause, queue and shutdown rules, with a scripted transport and no real waiting."""

import logging
import threading
from collections.abc import Callable

import pytest
from mock_receiver import wait_until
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
