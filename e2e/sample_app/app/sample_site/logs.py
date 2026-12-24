"""The sample app's own log format."""

import logging


class NoTextFormatter(logging.Formatter):
    """Level, logger and exception class only: never the message, its arguments or a traceback."""

    def format(self, record: logging.LogRecord) -> str:
        error = record.exc_info[1] if record.exc_info else None
        return f"{record.levelname} {record.name} {type(error).__name__ if error else '-'}"
