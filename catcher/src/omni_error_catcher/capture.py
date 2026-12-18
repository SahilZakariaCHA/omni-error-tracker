"""Copies what a report needs out of an exception, on the app's thread, then queues it.

Only type names, file paths, function names and line numbers are copied. The exception,
its message, frames and local variables are never queued. Exceptions are never changed.
"""

import time
import uuid
import weakref
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .report import Captured, RawFrame
from .sender import Sender

SHUTDOWN_FLUSH_SECONDS = 2.0
# Seconds during which the same exception object counts as already reported. Django and
# Celery log the errors they signal, and app code often logs an error and then re-raises it.
_REPEAT_SECONDS = 60.0
# Built-in exceptions such as ValueError refuse weak references, so the last few reported
# are held directly. Otherwise a new exception at a reused memory address could be taken
# for an old one. This keeps at most this many alive, until newer errors replace them.
_RECENT_LIMIT = 8
_clock = time.monotonic

_sender: Sender | None = None
_recent: "deque[tuple[float, Any]]" = deque(maxlen=_RECENT_LIMIT)
current_task_name: Callable[[], str | None] = lambda: None
"""Replaced by the Celery hooks, so errors logged inside a task carry its name."""


def activate(sender: Sender) -> None:
    global _sender
    _sender = sender


def deactivate() -> None:
    global _sender, current_task_name
    _sender, current_task_name = None, lambda: None
    _recent.clear()


def is_active() -> bool:
    return _sender is not None


def flush(timeout: float) -> bool:
    sender = _sender
    return True if sender is None else sender.flush(timeout)


def capture_exception(
    exc: BaseException, route: str | None = None, task: str | None = None
) -> None:
    """Queue a report about exc. Never raises and never waits."""
    try:
        sender = _sender
        if sender is None or sender.is_sending() or _seen_recently(exc):
            return
        if not sender.has_room():
            return
        captured = Captured(
            error_type=_error_type(type(exc)),
            route=route,
            task=task if task is not None else current_task_name(),
            event_id=str(uuid.uuid4()),
            timestamp=_timestamp(),
            frames=_frames(exc),
        )
        if sender.submit(captured):
            _remember(exc)
    except Exception:  # noqa: BLE001, S110 - a fault in the catcher must never reach the app
        pass


def _error_type(cls: type) -> str:
    module = getattr(cls, "__module__", None)
    name = getattr(cls, "__qualname__", None) or getattr(cls, "__name__", "")
    return name if module in (None, "builtins") else f"{module}.{name}"


def _frames(exc: BaseException) -> tuple[RawFrame, ...]:
    """(file, function, line) for each frame, crash first. Source files are never read."""
    frames = []
    traceback = exc.__traceback__
    while traceback is not None:
        code = traceback.tb_frame.f_code
        frames.append((code.co_filename, code.co_name, traceback.tb_lineno))
        traceback = traceback.tb_next
    return tuple(reversed(frames))


def _timestamp() -> str:
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    return now.replace("+00:00", "Z")


def _seen_recently(exc: BaseException) -> bool:
    now = _clock()
    # list() copies the deque without releasing the GIL, so other threads can't change it
    # meanwhile. A garbage-collection finaliser that runs during the copy and reports an
    # error could, though: the copy then fails, capture_exception() catches that, and this
    # one report is lost. That needs a finaliser that logs errors, so it is rare.
    for reported_at, held in list(_recent):
        target = held() if isinstance(held, weakref.ref) else held
        if target is exc and now - reported_at < _REPEAT_SECONDS:
            return True
    return False


def _remember(exc: BaseException) -> None:
    try:
        held: Any = weakref.ref(exc)
    except TypeError:
        held = exc
    _recent.append((_clock(), held))
