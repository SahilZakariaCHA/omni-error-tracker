"""What the jobs' processes log: fixed lines only, whoever wrote them (step 6, D7). Fake data only."""

import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from django.db import connection

from jobs.schedule import app as beat_app
from tests.jobs_support import (
    PLANTED,
    PROBE_QUEUE,
    TRACKER,
    beat_environment,
    broker,
    run,
    worker_environment,
)

WAIT_SECONDS = 30
# Sets logging up as the service does, then writes a warning and a traceback through every logger
# that exists once the service's modules are loaded.
WRITE_THROUGH_EVERY_LOGGER = f"""
import importlib, logging, sys, warnings
from jobs.%s import app
for name in ("celery.apps.worker", "celery.apps.beat", "celery.worker.request", "celery.app.trace", "celery.beat",
             "celery.concurrency.prefork", "celery.worker.consumer", "kombu.transport.redis", "billiard.pool",
             "celery.utils.dispatch.signal", "celery.fixups.django", "kombu.pidbox"):
    importlib.import_module(name)
from billiard.util import get_logger
get_logger()
app.log.setup(loglevel="WARNING", redirect_stdouts=True)
names = [None, "a.library.of.its.own", "jobs.some.module", *sorted(logging.root.manager.loggerDict)]
for name in names:
    logger = logging.getLogger(name)
    logger.warning("text {PLANTED} %%s", "{PLANTED}")
    try:
        raise ValueError("{PLANTED}")
    except ValueError:
        logger.exception("failed on {PLANTED}")
print("{PLANTED}")
print("{PLANTED}", file=sys.stderr)
warnings.warn("{PLANTED}")
sys.__stdout__.write("\\n".join(["names", *map(str, names)]))
"""


def withheld(level: str, error: str) -> str:
    return rf"\S+ \S+ \[\d+\] \[{level.upper()}\] celery {level}: details withheld \({error}\)"


@pytest.mark.parametrize(("module", "environment"), [("celery_app", worker_environment),
                                                     ("schedule", beat_environment)], ids=["workers", "beat"])
def test_every_logger_keeps_only_the_level_and_error_class(module: str, environment) -> None:
    result = run("-c", WRITE_THROUGH_EVERY_LOGGER % module, environment=environment())
    assert result.returncode == 0, result.stderr[-2000:]
    assert PLANTED not in result.stdout + result.stderr
    names = result.stdout.split("names\n")[1].split("\n")
    assert {"None", "celery", "celery.task", "celery.beat", "celery.pool", "celery.app.trace", "celery.redirected",
            "celery.worker.request", "kombu.transport.redis", "multiprocessing"} <= set(names)
    lines = result.stderr.splitlines()
    unexpected = [line for line in lines
                  if not re.fullmatch(f"{withheld('warning', '-')}|{withheld('error', 'ValueError')}", line)]
    assert unexpected == []
    # Every logger still leaves a trace, once: nothing is silenced or written twice.
    assert len([line for line in lines if "ValueError" in line]) == len(names)
    assert len(lines) >= 2 * len(names) + 2


class Worker:
    """A real worker on the probe queue, logged in as tracker_worker."""

    def __init__(self, log: Path) -> None:
        self.log = log
        db = connection.settings_dict
        with log.open("wb") as output:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "celery", "--quiet", "-A", "tests.job_probe", "worker", "-Q", PROBE_QUEUE, "-c", "1",
                 "--loglevel", "INFO"],
                cwd=TRACKER, env=worker_environment(TRACKER_DB_NAME=db["NAME"]), stdout=output, stderr=output)

    def wait_for(self, text: str) -> str:
        """The log once it holds this text."""
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline and self.process.poll() is None:
            if text in self.log.read_text():
                return self.log.read_text()
            time.sleep(0.1)
        pytest.fail(f"the worker never logged {text!r}:\n{self.log.read_text()[-3000:]}")

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


@pytest.fixture
def worker(db, tmp_path):
    client = broker()
    client.flushdb()
    started = Worker(tmp_path / "worker.log")
    yield started
    started.stop()
    client.flushdb()


def send(name: str, **options: Any) -> None:
    beat_app.send_task(name, queue=PROBE_QUEUE, **options)


def test_a_failed_job_logs_its_error_class_and_sqlstate_only(worker) -> None:
    """Through a real worker, whose own lines about the failure are there too."""
    for name in ("probe.unwrapped", "probe.database_error", "probe.done"):
        send(name)
    log = worker.wait_for("job=probe.done")
    assert PLANTED not in log
    assert re.search(r"\[ERROR\] job=probe.database_error status=failed seconds=\d+\.\d "
                     r"error=InvalidTextRepresentation sqlstate=22P02 constraint=-$", log, re.MULTILINE)
    assert re.search(r"\[INFO\] job=probe.done status=ok seconds=\d+\.\d rows=3$", log, re.MULTILINE)
    # Celery's own line for each failed task, the unwrapped one included.
    assert len(re.findall(withheld("error", "DataError"), log)) == 2
    others = [line for line in log.splitlines()
              if " job=probe." not in line and "details withheld" not in line]
    assert others == []


def test_a_message_that_expired_in_the_queue_is_logged(worker) -> None:
    """Celery drops it with an INFO line at most, so a job that never gets its turn would leave no trace."""
    send("probe.database_error", expires=datetime(2026, 1, 1, tzinfo=UTC))
    send("probe.done")
    log = worker.wait_for("job=probe.done")
    assert re.search(r"\[WARNING\] job=probe.database_error status=expired seconds=0.0$", log, re.MULTILINE)
    assert "status=failed" not in log


def test_a_job_that_loses_its_database_session_fails_and_can_run_again(worker) -> None:
    """Its lock goes with the session. A second run that found it held would log `skipped`."""
    send("probe.lost_session")
    send("probe.lost_session")
    send("probe.done")
    log = worker.wait_for("job=probe.done")
    assert len(re.findall(r"\[ERROR\] job=probe.lost_session status=failed .* sqlstate=57P01 constraint=-$", log,
                          re.MULTILINE)) == 2
    assert "status=skipped" not in log
