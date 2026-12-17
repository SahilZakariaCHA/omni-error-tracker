"""Reports log records at ERROR or above that carry an exception.

The record's message and arguments are never read. Usable in a LOGGING setting as
"omni_error_catcher.log_handler.CatcherHandler" for loggers that don't propagate.
"""

import logging

from .capture import capture_exception

# These loggers repeat errors the signals already report, or are the catcher's own. The
# django.security loggers mostly record bad Host headers sent by bots.
_IGNORED = (
    "django.request",
    "django.security",
    "celery.app.trace",
    "celery.worker.request",
    "omni_error_catcher",
)


class CatcherHandler(logging.Handler):
    def __init__(self, level: int = logging.ERROR) -> None:
        super().__init__(level)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if _is_ignored(record.name) or not record.exc_info:
                return
            exc = record.exc_info[1]
            if isinstance(exc, BaseException):
                capture_exception(exc, route=_current_route())
        except Exception:  # noqa: BLE001, S110
            pass

    def handleError(self, record: logging.LogRecord) -> None:
        """The default prints the record, message included, to stderr."""


def attach(logger: logging.Logger) -> None:
    if not any(isinstance(handler, CatcherHandler) for handler in logger.handlers):
        logger.addHandler(CatcherHandler())


def detach(logger: logging.Logger) -> None:
    for handler in [h for h in logger.handlers if isinstance(h, CatcherHandler)]:
        logger.removeHandler(handler)


def _is_ignored(name: str) -> bool:
    return any(name == ignored or name.startswith(ignored + ".") for ignored in _IGNORED)


def _current_route() -> str | None:
    try:
        from .middleware import current_route
    except ImportError:
        return None
    return current_route()
