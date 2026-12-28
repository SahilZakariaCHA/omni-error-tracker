"""The after-every-test check on the sample apps' own logs, given sample lines. No Docker."""

from collections import Counter

import pytest
from log_checks import sample_problems

GUNICORN = "[2026-01-01 00:00:00 +0000] [1] "
CLEAN = (GUNICORN + "[INFO] Starting gunicorn 27.0.1",
         GUNICORN + "[INFO] Listening at: http://0.0.0.0:8000 (1)",
         GUNICORN + "[INFO] Booting worker with pid: 7",
         "INFO celery.worker.strategy -",
         "WARNING django.request -",
         "ERROR celery.app.trace ValueError",
         "ERROR django.request IntegrityError")
DROPPED = "WARNING omni_error_catcher.sender Omni error catcher dropped 3 report(s). Last answer from the receiver: none."
KILLED = "[ERROR] Worker (pid:7) was sent SIGKILL! Perhaps out of memory?"
TRACEBACK = ("Traceback (most recent call last):", '  File "records/views.py", line 3, in patient', "ValueError: text")


def check(*lines: str, expected: tuple[str, ...] = ()) -> list[str]:
    return sample_problems("sample-web", "\n".join(lines), Counter(expected))


def test_a_clean_log_passes() -> None:
    assert check(*CLEAN) == []


@pytest.mark.parametrize("text", [
    DROPPED,
    "ERROR omni_error_catcher -",
    GUNICORN + KILLED,
    GUNICORN + "[WARNING] Worker (pid:7) was sent SIGSEGV!",
    GUNICORN + "[CRITICAL] WORKER TIMEOUT (pid:7)",
    GUNICORN + "[ERROR] Worker (pid:7) exited with code 1.",
    GUNICORN + "[INFO] a line gunicorn doesn't usually write",
    "Process 'ForkPoolWorker-1' pid:8 exited with 'signal 9 (SIGKILL)'",
    "ERROR celery.worker.request WorkerLostError",
    "CRITICAL celery.worker -",
    "Segmentation fault",
], ids=["dropped", "catcher", "killed", "segfault", "timeout", "exit code", "gunicorn info", "celery child",
        "lost task", "critical", "not a log line"])
def test_each_fault_fails(text: str) -> None:
    assert len(check(*CLEAN, text)) == 1


def test_every_line_of_a_traceback_fails() -> None:
    assert len(check(*TRACEBACK)) == len(TRACEBACK)


def test_a_declared_line_passes_and_gunicorns_time_and_pid_are_left_off() -> None:
    assert check(*CLEAN, GUNICORN + KILLED, *TRACEBACK, expected=(KILLED, *TRACEBACK)) == []


def test_a_declared_line_is_matched_whole() -> None:
    longer = DROPPED + " Jane"

    assert len(check(longer, expected=(DROPPED,))) == 2  # the longer line, and the declared one is missing


def test_a_line_is_excused_only_as_often_as_it_was_declared() -> None:
    assert len(check(DROPPED, DROPPED, expected=(DROPPED,))) == 1
    assert check(DROPPED, DROPPED, expected=(DROPPED, DROPPED)) == []


def test_a_declared_line_that_never_came_fails() -> None:
    """Otherwise it would excuse a real fault later in the run."""
    assert len(check(*CLEAN, expected=(DROPPED,))) == 1


def test_a_problem_never_quotes_the_line() -> None:
    """The line may be a leak, so it is named by its number."""
    [found] = check(CLEAN[0], "No record for Jane Testpatient")

    assert "Jane" not in found and "line 2" in found and "sample-web" in found


def test_an_empty_log_is_an_error_not_a_pass() -> None:
    with pytest.raises(ValueError, match="empty"):
        check("")
