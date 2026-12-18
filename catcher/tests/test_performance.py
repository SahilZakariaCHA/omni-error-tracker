"""The app keeps its speed whatever the receiver does."""

import socket
import statistics
import sys
import threading
import time
from collections.abc import Iterator

import django_site
import pytest
from django.test import Client
from mock_receiver import Answer, MockReceiver
from omni_error_catcher import capture
from omni_error_catcher.config import Config
from omni_error_catcher.startup import install, uninstall
from test_django import roots_for

REQUESTS = 40


def start(port: int) -> None:
    install(Config("localhost", port, True, "fake-key-123", "sample-app", "production"), roots_for({}))


def timed_failures(count: int = REQUESTS) -> list[float]:
    client = Client(raise_request_exception=False)
    durations = []
    for _ in range(count):
        started = time.perf_counter()
        assert client.get("/fail/").status_code == 500
        durations.append(time.perf_counter() - started)
    return durations


@pytest.fixture(autouse=True)
def stop() -> Iterator[None]:
    django_site.behaviour.update(view=None, middleware=None)
    yield
    uninstall()


@pytest.fixture
def silent_receiver() -> Iterator[int]:
    """Accepts connections and never answers."""
    with socket.create_server(("127.0.0.1", 0), backlog=50) as server:
        yield server.getsockname()[1]


def waiting_reports() -> int:
    """Reports queued but not yet sent."""
    assert capture._sender is not None
    return capture._sender._state.queue.qsize()


def test_receiver_that_never_answers(silent_receiver: int) -> None:
    start(silent_receiver)
    assert max(timed_failures(REQUESTS * 4)) < 0.5  # The queue fills; nothing waits.
    assert capture.is_active()
    assert capture._sender is not None and not capture._sender.has_room()


def test_receiver_that_is_down() -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        start(unused.getsockname()[1])
        assert max(timed_failures()) < 0.5
        assert capture.is_active()
        assert waiting_reports() > 0  # Still retrying the first one.


def test_slow_receiver(receiver: MockReceiver) -> None:
    receiver.default = Answer(delay=2)
    start(receiver.port)
    assert max(timed_failures()) < 0.5
    assert capture.is_active()
    assert waiting_reports() > 0


def test_request_thread_never_opens_a_connection(receiver: MockReceiver) -> None:
    connecting_threads: set[int] = set()

    def audit(event: str, _args: tuple) -> None:
        if event == "socket.connect" and watching:
            connecting_threads.add(threading.get_ident())

    watching = True
    sys.addaudithook(audit)
    try:
        start(receiver.port)
        timed_failures(5)
        assert capture.flush(5)
    finally:
        watching = False
    assert len(receiver.received) == 5
    assert connecting_threads
    assert threading.get_ident() not in connecting_threads


@pytest.mark.parametrize("path", ["/fail/", "/patients/"])
def test_requests_are_not_measurably_slower(
    path: str, receiver: MockReceiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alternates requests with the catcher on and off, and compares the medians.

    The catcher stays installed and its reports are really sent, so the background thread
    competes with the requests as it would in an app. "Off" only skips the capture.
    """
    start(receiver.port)
    running = capture._sender
    client = Client(raise_request_exception=False)
    on: list[float] = []
    off: list[float] = []
    for _ in range(5):
        client.get(path)
    for _ in range(200):
        for active, durations in ((running, on), (None, off)):
            monkeypatch.setattr(capture, "_sender", active)
            started = time.perf_counter()
            client.get(path)
            durations.append(time.perf_counter() - started)
    monkeypatch.setattr(capture, "_sender", running)
    slower = statistics.median(on) - statistics.median(off)
    assert slower < max(0.002, statistics.median(off) * 0.25), (on, off)
