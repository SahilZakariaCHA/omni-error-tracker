"""gunicorn settings for the receiver (step 4). gunicorn reads this file when started in tracker/:

    gunicorn config.wsgi_receiver:application

These are the request limits and timeouts gunicorn has. It has no timeout for a client that sends
its headers or body slowly, so each such client holds a thread: a proxy or load balancer in front
must buffer requests and time out slow clients (step 10). Command-line options override these.
"""

import logging

wsgi_app = "config.wsgi_receiver:application"

# Threads keep connections alive; gunicorn's sync worker closes every one. Each thread holds its
# own database connection, so workers x threads counts in the connection budget.
worker_class = "gthread"
workers = 2
threads = 4
# Longer than the load balancer's idle timeout (an open team question: at least 30 seconds).
keepalive = 35
# A worker whose main loop stops answering the master is restarted after this long.
timeout = 30
graceful_timeout = 10

# The receiver needs one short request line and a few short headers. gunicorn answers anything
# bigger with its own 400 before the receiver runs.
limit_request_line = 1024
limit_request_fields = 32
limit_request_field_size = 2048

# No access log: it would hold paths and client addresses.
accesslog = None
loglevel = "info"

# gunicorn's own lines that hold only its version, the listening address, worker class, pids and
# signal names. Every other line it writes may quote what a client sent (a request line, a header
# name, a bad method) or the client's address, so its text is withheld.
LIFECYCLE = (
    "Starting gunicorn ", "Listening at: ", "Using worker: ", "Booting worker with pid: ",
    "Worker exiting (pid: ", "WORKER TIMEOUT (pid:", "Worker (pid:", "Handling signal: ",
    "Shutting down: ", "graceful stop of workers", "Quick shutdown requested",
)
WITHHELD = "gunicorn %s: details withheld (%s)"


class WithholdRequestText(logging.Filter):
    """Keeps gunicorn's lifecycle lines and replaces every other line with fixed text."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and record.msg.startswith(LIFECYCLE):
            return True
        error = record.exc_info[1] if record.exc_info else None
        record.msg = WITHHELD
        record.args = (record.levelname.lower(), type(error).__name__ if error else "-")
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True


logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "root": {"level": "WARNING", "handlers": []},
    "filters": {"withhold": {"()": WithholdRequestText}},
    "formatters": {
        "generic": {"format": "%(asctime)s [%(process)d] [%(levelname)s] %(message)s",
                    "datefmt": "[%Y-%m-%d %H:%M:%S %z]"},
    },
    "handlers": {
        "error_console": {"class": "logging.StreamHandler", "formatter": "generic",
                          "stream": "ext://sys.stderr"},
        "drop": {"class": "logging.NullHandler"},
    },
    "loggers": {
        "gunicorn.error": {"level": "INFO", "handlers": ["error_console"], "filters": ["withhold"],
                           "propagate": False},
        "gunicorn.access": {"level": "CRITICAL", "handlers": ["drop"], "propagate": False},
    },
}
