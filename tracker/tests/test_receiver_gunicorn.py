"""The receiver's gunicorn settings: limits, timeouts and a log that never quotes a client."""

import io
import logging
import runpy
import sys
from pathlib import Path

import pytest

CONF = runpy.run_path(str(Path(__file__).resolve().parents[1] / "gunicorn.conf.py"))
FAKE_SSN = "000-12-3456"
CLIENT_IP = "192.0.2.77"


def test_threads_keep_connections_alive() -> None:
    assert CONF["worker_class"] == "gthread"
    assert CONF["threads"] >= 2
    assert CONF["keepalive"] > 30


def test_requests_are_limited_and_workers_time_out() -> None:
    assert CONF["limit_request_line"] == 1024
    assert CONF["limit_request_fields"] == 32
    assert CONF["limit_request_field_size"] == 2048
    assert 0 < CONF["timeout"] <= 30
    assert 0 < CONF["graceful_timeout"] < CONF["timeout"]


def test_there_is_no_access_log() -> None:
    assert CONF["accesslog"] is None
    loggers = CONF["logconfig_dict"]["loggers"]
    assert loggers["gunicorn.access"]["handlers"] == ["drop"]
    assert loggers["gunicorn.error"]["filters"] == ["withhold"]
    assert loggers["gunicorn.error"]["propagate"] is False


def formatted(record: logging.LogRecord) -> str:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    handler.addFilter(CONF["WithholdRequestText"]())
    handler.handle(record)
    return stream.getvalue()


def a_record(level: int, msg: str, args: tuple = (), exc_info=None) -> logging.LogRecord:
    return logging.LogRecord("gunicorn.error", level, "glogging.py", 1, msg, args, exc_info)


def test_a_refused_request_line_is_withheld() -> None:
    text = formatted(a_record(logging.WARNING, f"Invalid request from ip={CLIENT_IP}: Invalid HTTP method: 'ZQ'"))
    assert text == "WARNING gunicorn warning: details withheld (-)\n"


def test_a_failed_request_keeps_only_the_error_class() -> None:
    try:
        raise ValueError(FAKE_SSN)
    except ValueError:
        exc_info = sys.exc_info()
    text = formatted(a_record(logging.ERROR, "Error handling request %s %s", ("POST", f"/patients/{FAKE_SSN}"),
                              exc_info))
    assert text == "ERROR gunicorn error: details withheld (ValueError)\n"


@pytest.mark.parametrize(("msg", "args"), [("Booting worker with pid: %s", (4242,)),
                                            ("Starting gunicorn %s", ("27.0.1",)),
                                            ("WORKER TIMEOUT (pid:%s)", (4242,))])
def test_lifecycle_lines_are_kept(msg: str, args: tuple) -> None:
    assert formatted(a_record(logging.INFO, msg, args)).endswith((msg % args) + "\n")


def test_an_unknown_line_is_withheld() -> None:
    assert "details withheld" in formatted(a_record(logging.INFO, f"Something new about {CLIENT_IP}"))
