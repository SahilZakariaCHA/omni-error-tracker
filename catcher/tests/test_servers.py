"""The catcher inside real gunicorn and Celery prefork processes."""

import os
import re
import signal
import socket
import subprocess
import sys
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from mock_receiver import Answer, MockReceiver, wait_until

TESTS = Path(__file__).resolve().parent
BIN = Path(sys.executable).parent
CELERY = [str(BIN / "celery"), "-A", "server_celery", "worker", "--pool", "prefork"]
CELERY += ["--concurrency", "2", "--without-mingle", "--without-gossip", "--without-heartbeat"]


@pytest.fixture
def server_env(receiver: MockReceiver, certificate: tuple[Path, Path]) -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(TESTS), str(TESTS.parent.parent / "contract/tests")]),
        "SSL_CERT_FILE": str(certificate[0]),
        "OMNI_ERROR_ENABLED": "true",
        "OMNI_ERROR_URL": receiver.url,
        "OMNI_ERROR_KEY": "fake-key-123",
        "OMNI_ERROR_APP": "sample-app",
        "OMNI_ERROR_ENVIRONMENT": "staging",
    }


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def get(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


class Server:
    def __init__(self, process: subprocess.Popen, url: str) -> None:
        self.process = process
        self.url = url

    def stop(self) -> None:
        """Stop gracefully, so every worker flushes its reports before exiting."""
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
        self.process.wait(timeout=20)


@pytest.fixture(params=[False, True], ids=["no_preload", "preload"])
def gunicorn(request: pytest.FixtureRequest, server_env: dict[str, str]) -> Iterator[Server]:
    port = free_port()
    command = [str(BIN / "gunicorn"), "server_wsgi:application", "--bind", f"127.0.0.1:{port}"]
    command += ["--workers", "3", "--graceful-timeout", "10", "--log-level", "warning"]
    command += ["--preload"] if request.param else []
    server = Server(subprocess.Popen(command, env=server_env, cwd=TESTS), f"http://127.0.0.1:{port}")
    try:
        wait_until(lambda: _answers(server.url), timeout=20)
        yield server
    finally:
        server.stop()


def _answers(url: str) -> bool:
    try:
        return get(f"{url}/patients/") == 200
    except OSError:
        return False


def test_gunicorn_workers_report_every_error_once(
    gunicorn: Server, receiver: MockReceiver
) -> None:
    for _ in range(12):
        assert get(f"{gunicorn.url}/fail/") == 500
    for _ in range(4):
        assert get(f"{gunicorn.url}/log/") == 200
    receiver.wait_for(16, timeout=20)
    gunicorn.stop()  # Anything still queued anywhere, a late duplicate included, is sent now.
    received = receiver.received
    reports = [r.report for r in received]
    assert len(reports) == 16
    assert len({r["event_id"] for r in reports}) == 16
    assert sorted((r["error_type"], r["route"]) for r in reports) == sorted(
        [("ValueError", "/fail/")] * 12 + [("KeyError", "/log/")] * 4
    )
    assert all(f["file"] == "django_site.py" for r in reports for f in r["frames"][:1])
    assert "Jane" not in "".join(r.everything for r in received)


def test_reports_queued_at_shutdown_are_sent(
    server_env: dict[str, str], receiver: MockReceiver
) -> None:
    """Reports still queued when gunicorn stops are sent before the worker exits."""
    receiver.default = Answer(delay=0.3)
    port = free_port()
    command = [str(BIN / "gunicorn"), "server_wsgi:application", "--bind", f"127.0.0.1:{port}"]
    process = subprocess.Popen(command + ["--log-level", "warning"], env=server_env, cwd=TESTS)
    url = f"http://127.0.0.1:{port}"
    try:
        wait_until(lambda: _answers(url), timeout=20)
        for _ in range(4):
            get(f"{url}/fail/")
    finally:
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=20)
    # Sending takes 1.2 seconds in all, within the 2-second limit at shutdown.
    assert len(receiver.received) == 4


def unsent_at_shutdown(output: str) -> list[int]:
    """What each process says it couldn't send. Any other line of the catcher's is an error."""
    lines = [line for line in output.splitlines() if "Omni error catcher" in line]
    found = [
        re.fullmatch(r"Omni error catcher: (\d+) report\(s\) not sent before shutdown\.", line)
        for line in lines
    ]
    assert all(found), lines
    return [int(match[1]) for match in found if match]


def test_gunicorn_workers_log_what_they_could_not_send(
    server_env: dict[str, str], receiver: MockReceiver
) -> None:
    receiver.default = Answer(delay=30)
    port = free_port()
    command = [str(BIN / "gunicorn"), "server_wsgi:application", "--bind", f"127.0.0.1:{port}"]
    process = subprocess.Popen(
        command + ["--workers", "2", "--log-level", "warning"],
        env=server_env, cwd=TESTS, stderr=subprocess.PIPE, text=True,
    )
    try:
        wait_until(lambda: _answers(f"http://127.0.0.1:{port}"), timeout=20)
        for _ in range(5):
            assert get(f"http://127.0.0.1:{port}/fail/") == 500
    finally:
        process.send_signal(signal.SIGTERM)
        _, output = process.communicate(timeout=20)
    assert process.returncode == 0
    assert sum(unsent_at_shutdown(output)) == 5


def test_celery_pool_processes_log_what_they_could_not_send(
    server_env: dict[str, str], receiver: MockReceiver, tmp_path: Path
) -> None:
    receiver.default = Answer(delay=30)
    env = {**server_env, "TEST_BROKER_FOLDER": str(tmp_path)}
    process = subprocess.Popen(
        CELERY, env=env, cwd=TESTS, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    script = "import server_celery as s; s.log_three_then_fail.delay('Jane Testpatient')"
    try:
        subprocess.run([sys.executable, "-c", script], env=env, cwd=TESTS, check=True, timeout=60)
        receiver.wait_for(1, timeout=40)  # The worker finishes the task before it stops.
    finally:
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate(timeout=30)
    assert process.returncode == 0
    assert sum(unsent_at_shutdown(output)) == 4


@pytest.fixture
def celery_worker(server_env: dict[str, str], tmp_path: Path) -> Iterator[dict[str, str]]:
    env = {**server_env, "TEST_BROKER_FOLDER": str(tmp_path)}
    process = subprocess.Popen(
        CELERY, env=env, cwd=TESTS, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    try:
        yield env
    finally:
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate(timeout=30)
        assert b"Omni error catcher" not in output, output.decode(errors="replace")[-3000:]


def test_celery_prefork_workers_report_tasks(
    celery_worker: dict[str, str], receiver: MockReceiver
) -> None:
    script = (
        "import server_celery as s\n"
        "for _ in range(6): s.fail.delay('Jane Testpatient')\n"
        "for _ in range(3): s.log.delay('Jane Testpatient')\n"
    )
    subprocess.run(
        [sys.executable, "-c", script], env=celery_worker, cwd=TESTS, check=True, timeout=60
    )
    received = receiver.wait_for(9, timeout=40)
    reports = [r.report for r in received]
    assert sorted((r["error_type"], r["task"], r["route"]) for r in reports) == sorted(
        [("ValueError", "records.tasks.fail", None)] * 6
        + [("KeyError", "records.tasks.log", None)] * 3
    )
    assert len({r["event_id"] for r in reports}) == 9
    assert "Jane" not in "".join(r.everything for r in received)
