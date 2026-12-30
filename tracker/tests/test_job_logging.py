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

from jobs.runner import LOCK_SPACE
from jobs.schedule import app as beat_app
from tests.helpers import raw_connection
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
LOCK_FREE_SECONDS = 15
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


# Beat's own service, as its command builds it, with entries it can't send. The first fails for real, with
# nothing listening at the broker's address. The others fail with an error that quotes a planted value.
FAIL_TO_SEND = f"""
from celery.beat import Service
from jobs.schedule import app
app.log.setup(loglevel="WARNING", redirect_stdouts=True)
scheduler = Service(app, scheduler_cls=app.conf.beat_scheduler, schedule_filename="%s").get_scheduler()
rollup = scheduler.schedule["jobs.rollup"]
with app.connection_for_write("redis://127.0.0.1:1/14") as nowhere:
    scheduler.apply_entry(rollup, producer=scheduler.Producer(nowhere, auto_declare=False))

class Refusing:
    def __getattr__(self, name):
        raise ConnectionError("{PLANTED}")

scheduler.apply_entry(scheduler.schedule["jobs.cleanup"], producer=Refusing())
foreign = dict(schedule=60, args=(), kwargs=dict(), options=dict(), app=app)
scheduler.apply_entry(scheduler.Entry(name="{PLANTED}", task="{PLANTED}", **foreign), producer=Refusing())
scheduler.apply_entry(scheduler.Entry(name="jobs.rollup", task="{PLANTED}", **foreign), producer=Refusing())
scheduler.close()
"""


def test_beat_names_a_job_it_could_not_send_only_if_it_is_scheduled_here(tmp_path) -> None:
    """Beat keeps its schedule in a file, so an entry isn't always one of ours."""
    result = run("-c", FAIL_TO_SEND % (tmp_path / "beat"), environment=beat_environment())
    assert result.returncode == 0, result.stderr[-2000:]
    assert PLANTED not in result.stdout + result.stderr
    lines = result.stderr.splitlines()
    assert len(lines) == 4, result.stderr
    assert re.fullmatch(r"\S+ \S+ \[\d+\] \[ERROR\] job=jobs.rollup status=not_sent error=OperationalError", lines[0])
    assert re.fullmatch(r"\S+ \S+ \[\d+\] \[ERROR\] job=jobs.cleanup status=not_sent error=ConnectionError", lines[1])
    for line in lines[2:]:
        assert re.fullmatch(withheld("error", "SchedulingError"), line)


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


@pytest.mark.parametrize(("name", "error"), [("probe.hung", "TimeLimitExceeded"), ("probe.killed", "WorkerLostError")])
def test_a_killed_job_logs_one_failed_line_and_frees_its_lock(worker, name: str, error: str) -> None:
    """The job can't write its line, so the worker's parent process does. The next job runs under the same lock."""
    send(name)
    send("probe.done")
    worker.wait_for(f"job={name} ")
    worker.wait_for("job=probe.done")
    worker.stop()
    log = worker.log.read_text()
    assert len(re.findall(f"job={name} ", log)) == 1, log
    assert re.search(rf"\[ERROR\] job={name} status=failed seconds=- error={error} sqlstate=- constraint=-$", log,
                     re.MULTILINE)
    assert re.search(r"\[INFO\] job=probe.done status=ok ", log)
    assert "status=skipped" not in log


def test_a_job_killed_in_the_middle_of_a_statement_frees_its_lock_within_seconds(worker) -> None:
    """Postgres would otherwise finish the statement first, and every run until then would be skipped."""
    send("probe.killed_in_a_statement")
    worker.wait_for("job=probe.killed_in_a_statement status=failed")
    deadline = time.monotonic() + LOCK_FREE_SECONDS
    with raw_connection() as session:
        while not session.execute("SELECT pg_try_advisory_lock(%s, 9005)", [LOCK_SPACE]).fetchone()[0]:
            assert time.monotonic() < deadline, "the killed job's lock is still held"
            time.sleep(0.2)


def test_an_ordinary_failure_logs_one_line(worker) -> None:
    """Celery's failure signal fires for it too, and the job has already logged it."""
    send("probe.database_error")
    send("probe.done")
    worker.wait_for("job=probe.done")
    worker.stop()
    log = worker.log.read_text()
    assert len(re.findall("job=probe.database_error ", log)) == 1, log


def test_the_real_rollup_runs_in_a_real_worker(worker) -> None:
    """Under tracker_worker's own login, with the task the schedule names. The test database is empty."""
    send("jobs.rollup")
    log = worker.wait_for("job=jobs.rollup")
    assert re.search(r"\[INFO\] job=jobs.rollup status=ok seconds=\d+\.\d hours=2 rows=0$", log, re.MULTILINE)
