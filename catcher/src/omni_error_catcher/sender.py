"""Sends reports from a background thread, following the contract's retry rules.

The app's threads only ever call has_room() and submit(). Neither waits for anything.
"""

import itertools
import logging
import os
import queue
import random
import re
import threading
import time
import weakref
from collections.abc import Callable
from typing import Any, Protocol

from ._contract import PROTOCOL
from .transport import Answer

QUEUE_LIMIT = 100
DROP_WARNING_SECONDS = 300.0
# The part of the shutdown limit spent waiting. The rest is for the warning that time ran out.
_FLUSH_WAIT_SHARE = 0.95
_BACKOFF_SECONDS = (1.0, 4.0)
_MAX_ATTEMPTS: int = PROTOCOL["catcher"]["max_attempts"]
_PAUSE_SECONDS: int = PROTOCOL["catcher"]["pause_after_401_seconds"]
_RETRY_AFTER = PROTOCOL["retry_after_seconds"]

logger = logging.getLogger("omni_error_catcher")


class _Transport(Protocol):
    def send(self, body: bytes) -> Answer: ...


class _State:
    """Everything that belongs to one process. A forked child gets a new one."""

    def __init__(self) -> None:
        self.pid = os.getpid()
        # SimpleQueue.put can safely be interrupted by another put on the same thread, for
        # example when a destructor logs an error. Queue.put would deadlock.
        self.queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self.start_lock = threading.Lock()
        self.thread: threading.Thread | None = None
        # Set by the thread itself, so it is right from the thread's first line.
        self.thread_id: int | None = None
        self.closing = threading.Event()
        # Several threads add to this without a lock, so it can be slightly low.
        self.dropped = 0
        # Reports queued, and reports the thread is done with, sent or dropped. next() on a count
        # can't lose an update between threads. Only the sender thread changes `finished`.
        self.submitted = itertools.count()
        self.finished = 0
        # Set when an answer, or the lack of one, ends the sending at shutdown.
        self.abandoned = False
        # Set once reports lost at shutdown have been counted. Nothing more is logged after that.
        self.gave_up = False
        self.last_status: int | None = None
        self.last_warning: float | None = None


_senders: "weakref.WeakSet[Sender]" = weakref.WeakSet()


class Sender:
    def __init__(
        self,
        encode: Callable[[Any], bytes | None],
        new_transport: Callable[[], _Transport],
        wait: Callable[[threading.Event, float], bool] = threading.Event.wait,
        clock: Callable[[], float] = time.monotonic,
        jitter: Callable[[], float] = lambda: random.uniform(0.75, 1.25),
    ) -> None:
        self._encode = encode
        self._new_transport = new_transport
        self._wait = wait
        self._clock = clock
        self._jitter = jitter
        self._state = _State()
        _senders.add(self)

    def has_room(self) -> bool:
        """Whether another report fits. If not, it counts as dropped."""
        state = self._current_state()
        if state.queue.qsize() < QUEUE_LIMIT:
            return True
        state.dropped += 1
        return False

    def submit(self, item: Any) -> bool:
        """Queue a report, or drop it if the queue is full."""
        if not self.has_room():
            return False
        state = self._current_state()
        next(state.submitted)
        state.queue.put(item)
        self._ensure_thread(state)
        return True

    def start(self) -> None:
        """Start the thread now, so the app's threads never have to."""
        self._ensure_thread(self._current_state())

    def is_sending(self) -> bool:
        """Whether the calling thread is this sender's own."""
        return threading.get_ident() == self._state.thread_id

    def flush(self, timeout: float) -> bool:
        """Finish what is queued before the process exits, without waiting to retry.

        This is final: from then on, failed reports are dropped instead of retried, and a
        pause or Retry-After ends the sending. Call it only when the process is exiting.
        If time runs out, or sending ends early, one warning says how many weren't sent.
        """
        state = self._current_state()
        state.closing.set()
        if state.thread is None and state.queue.empty():
            return True
        self._ensure_thread(state)
        if state.thread is not None:
            done = threading.Event()
            state.queue.put(done)
            if done.wait(timeout * _FLUSH_WAIT_SHARE):
                if state.abandoned:
                    self._warn_about_unsent(state)
                return True
        self._warn_about_unsent(state)
        return False

    def reset_after_fork(self) -> None:
        """Start clean in a forked child. The parent sends whatever was queued."""
        was_running = self._state.thread is not None
        self._state = _State()
        if was_running:
            self.start()

    def _current_state(self) -> _State:
        # The fork hook normally does this. The check covers servers that fork in C.
        if self._state.pid != os.getpid():
            self.reset_after_fork()
        return self._state

    def _ensure_thread(self, state: _State) -> None:
        if state.thread is not None and state.thread.is_alive():
            return
        # If someone else is starting it, their thread will send this report too.
        if not state.start_lock.acquire(blocking=False):
            return
        try:
            if state.thread is None or not state.thread.is_alive():
                thread = threading.Thread(
                    target=self._run, args=(state,), name="omni-error-catcher", daemon=True
                )
                thread.start()
                state.thread = thread
        except RuntimeError:
            # No thread available, or Python is shutting down. The next report tries again.
            # Normally the thread was started with the catcher, so this is rare.
            pass
        finally:
            state.start_lock.release()

    def _run(self, state: _State) -> None:
        state.thread_id = threading.get_ident()
        transport: _Transport | None = None
        while True:
            item = state.queue.get()
            if isinstance(item, threading.Event):
                item.set()
                continue
            try:
                transport = transport or self._new_transport()
                if not self._deliver(state, transport, item):
                    self._abandon_queue(state)
                    continue
            except Exception:  # noqa: BLE001
                # Not logged: the text could hold anything. It shows up in the dropped count.
                state.dropped += 1
            state.finished += 1
            try:
                self._warn_about_drops(state)
            except Exception:  # noqa: BLE001, S110
                # A broken log handler in the app must not stop reports.
                pass

    def _deliver(self, state: _State, transport: _Transport, item: Any) -> bool:
        """Send one report. Returns False if the process is closing and a wait was due."""
        body = self._encode(item)
        if body is None:
            state.dropped += 1
            return True
        for attempt in range(_MAX_ATTEMPTS):
            answer = transport.send(body)
            state.last_status = answer.status
            if answer.status == 202:
                return True
            is_last = attempt == _MAX_ATTEMPTS - 1
            delay = self._delay_after(answer, attempt, is_last)
            retry = _is_retryable(answer) and not is_last
            if delay and self._wait(state.closing, delay):
                # A refused key has had its own warning. Any other report counts as not sent.
                state.finished += answer.status == 401
                return False
            if not retry:
                break
        # A refused key has just had its own warning.
        state.dropped += answer.status != 401
        return True

    def _delay_after(self, answer: Answer, attempt: int, is_last: bool) -> float:
        """How long nothing may be sent after this answer."""
        if answer.status == 401:
            logger.warning(
                "Omni error catcher: the receiver refused the app key. Pausing for %d seconds.",
                _PAUSE_SECONDS,
            )
            return _PAUSE_SECONDS
        if answer.status == 429:
            # The limit is per key, so this holds back the next report too.
            return _retry_after(answer.retry_after)
        if is_last or not _is_retryable(answer):
            return 0
        return _BACKOFF_SECONDS[attempt] * self._jitter()

    def _abandon_queue(self, state: _State) -> None:
        """Empty the queue at shutdown. Its reports stay unfinished, so flush() counts them."""
        state.abandoned = True
        while True:
            try:
                item = state.queue.get_nowait()
            except queue.Empty:
                return
            if isinstance(item, threading.Event):
                item.set()

    def _warn_about_unsent(self, state: _State) -> None:
        """Log how many reports were queued or being sent and never finished. Once per process, and never raises."""
        if state.gave_up:
            return
        state.gave_up = True
        unsent = next(state.submitted) - state.finished
        if not unsent:
            return
        try:
            logger.warning("Omni error catcher: %d report(s) not sent before shutdown.", unsent)
        except Exception:  # noqa: BLE001, S110
            # Logging may be closed by now, or broken. The process must still exit normally.
            pass

    def _warn_about_drops(self, state: _State) -> None:
        now = self._clock()
        recently = (
            state.last_warning is not None and now - state.last_warning < DROP_WARNING_SECONDS
        )
        if not state.dropped or recently or state.gave_up:
            return
        dropped, state.dropped, state.last_warning = state.dropped, 0, now
        logger.warning(
            "Omni error catcher dropped %d report(s). Last answer from the receiver: %s.",
            dropped,
            state.last_status or "none",
        )


def _is_retryable(answer: Answer) -> bool:
    if answer.final:
        return False
    return answer.status is None or answer.status == 429 or answer.status >= 500


def _retry_after(header: str | None) -> int:
    low, high = _RETRY_AFTER["min"], _RETRY_AFTER["max"]
    if header is None or not re.fullmatch(r"[0-9]{1,9}", header.strip()):
        return high
    return min(max(int(header), low), high)


def _reset_senders() -> None:
    for sender in list(_senders):
        try:
            sender.reset_after_fork()
        except Exception:  # noqa: BLE001, S110 - a fork must never fail because of the catcher
            pass


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_senders)
