"""The sample apps carry on as normal while the receiver is stopped or paused (step 5, phase 6a).

In each round both processes of both apps fail at the same moment, so every catcher is busy with a
report it can't deliver while the rest of the round is timed.
"""

import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pytest
from log_checks import SAMPLE_APP, app_reports, parse, sample_lines
from places import scan_then_recreate_samples
from sample import Answer, events_after, fail, last_event_id, visit
from stack import SAMPLE_SERVICES, Stack

from conftest import check_logs

LIMIT_SECONDS = 1.0
# Both sample apps run two processes, each with a catcher of its own.
PROCESSES = 2
REPEATS = 3
TASK_SECONDS = 15
DROP_SECONDS = 30
# Past the catcher's 5-second timeout, so the second round meets the retries. A report is dropped
# after about 19 seconds at the earliest, and the pause must end before that.
SECOND_ROUND_AFTER_SECONDS = 6.5
# Copied from the catcher's README and source, not imported, so a change to the text is noticed. A
# process warns at its first drop, so the count is 1, and then not again for 300 seconds.
DROPPED = "WARNING omni_error_catcher Omni error catcher dropped 1 report(s). Last answer from the receiver: none."
RECEIVED = "INFO celery.worker.strategy -"
SUCCEEDED, FAILED = "INFO celery.app.trace -", "ERROR celery.app.trace ValueError"


@dataclass(frozen=True)
class Round:
    # What was done, and how long each one took.
    seconds: dict[str, list[float]]
    # How many errors should have been reported.
    reports: int

    def show(self, name: str) -> None:
        for what, each in self.seconds.items():
            print(f"TIMES | {name} | {what} | n={len(each)} | median {sorted(each)[len(each) // 2] * 1000:.0f} ms"
                  f" | slowest {max(each) * 1000:.0f} ms")

    def too_slow(self) -> dict[str, list[float]]:
        return {what: slow for what, each in self.seconds.items()
                if (slow := [seconds for seconds in each if seconds >= LIMIT_SECONDS])}


def fail_in_every_process(stack: Stack) -> list[Answer]:
    """Each request is held for half a second, so two at once need both of sample-web's workers."""
    with ThreadPoolExecutor(max_workers=PROCESSES) as pool:
        answers = list(pool.map(lambda _: fail(stack, "slowly"), range(PROCESSES)))
    assert [answer.status for answer in answers] == [500] * PROCESSES
    assert len({answer.process for answer in answers}) == PROCESSES
    return answers


def run_tasks(stack: Stack, name: str, times: int, *, ends_with: str) -> float:
    """Queues a task `times` times at once. Returns the seconds from the worker receiving the first to
    finishing the last, from Docker's own timestamps."""
    seen = len(parse(stack.log("sample-worker", "--timestamps")))
    with ThreadPoolExecutor(max_workers=times) as pool:
        assert [answer.status for answer in pool.map(lambda _: visit(stack, f"/tasks/{name}/"), range(times))
                ] == [200] * times
    deadline = time.monotonic() + TASK_SECONDS
    while True:
        lines = parse(stack.log("sample-worker", "--timestamps"))[seen:]
        received = [line.at for line in lines if line.text == RECEIVED]
        finished = [line.at for line in lines if line.text == ends_with]
        if len(received) == len(finished) == times:
            return (max(finished) - min(received)).total_seconds()
        if time.monotonic() > deadline:
            pytest.fail(f"{name}: {len(finished)} of {times} tasks finished in {TASK_SECONDS} s")
        time.sleep(0.05)


def use_both_apps(stack: Stack) -> Round:
    """The held failures come first: from then on every process's catcher has something to send."""
    held = [answer.seconds for answer in fail_in_every_process(stack)]
    held_tasks = run_tasks(stack, "fail_slowly", PROCESSES, ends_with=FAILED)
    pages = [visit(stack, "/patients/") for _ in range(REPEATS)]
    failures = [fail(stack, "value-error") for _ in range(REPEATS)]
    assert [answer.status for answer in pages + failures] == [200] * REPEATS + [500] * REPEATS
    # If a failed task still held its process, these would be received but not finished.
    tasks = [run_tasks(stack, "succeed", 1, ends_with=SUCCEEDED) for _ in range(REPEATS)]
    failed_task = run_tasks(stack, "nightly_check", 1, ends_with=FAILED)
    return Round({"normal page": [answer.seconds for answer in pages],
                  "failing page": [answer.seconds for answer in failures],
                  "failing page held 500 ms": held,
                  "normal task": tasks, "failing task": [failed_task],
                  "two failing tasks held 500 ms": [held_tasks]}, reports=2 * PROCESSES + REPEATS + 1)


def round_that_is_stored(stack: Stack) -> Round:
    before = last_event_id(stack)
    normal = use_both_apps(stack)
    assert len(events_after(stack, before, expected=normal.reports)) == normal.reports
    assert normal.too_slow() == {}
    return normal


def a_new_error_in_every_process_is_stored(stack: Stack) -> None:
    """Every process's, because each has a sender thread of its own that must have survived."""
    before = last_event_id(stack)
    fail_in_every_process(stack)
    run_tasks(stack, "fail_slowly", PROCESSES, ends_with=FAILED)

    events = events_after(stack, before, expected=2 * PROCESSES)

    assert Counter(event.task for event in events) == {None: PROCESSES, "records.tasks.fail_slowly": PROCESSES}


def processes(stack: Stack) -> dict[str, set[str]]:
    return {service: stack.processes(service) for service in SAMPLE_SERVICES}


def wait_for(is_so: Callable[[], bool], seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not is_so() and time.monotonic() < deadline:
        time.sleep(0.2)


@pytest.fixture
def new_samples(stack: Stack) -> Iterator[None]:
    """New containers before the test, because an earlier warning would hide this one for 300 seconds,
    and after it, so that its warnings are in no later test's log. The old logs are checked first."""
    scan_then_recreate_samples(stack, {})
    yield
    check_logs(stack)
    scan_then_recreate_samples(stack, {})


def test_both_apps_carry_on_while_the_receiver_is_stopped(stack: Stack, new_samples: None) -> None:
    running = processes(stack)
    normal = round_that_is_stored(stack)

    with stack.receiver_stopped():
        stopped = use_both_apps(stack)
        for service in SAMPLE_SERVICES:
            for _ in range(PROCESSES):
                stack.expect_line(service, DROPPED)

        def dropped() -> dict[str, int]:
            return {service: sample_lines(stack.log(service)).count(DROPPED) for service in SAMPLE_SERVICES}

        wait_for(lambda: min(dropped().values()) >= PROCESSES, DROP_SECONDS)
        assert dropped() == dict.fromkeys(SAMPLE_SERVICES, PROCESSES)

    normal.show("normal")
    stopped.show("receiver stopped")
    assert stopped.too_slow() == {}
    stack.wait_until_quiet()  # what was still queued has arrived, so it can't pass for a new error
    a_new_error_in_every_process_is_stored(stack)
    assert processes(stack) == running


def test_both_apps_carry_on_while_the_receiver_is_paused(stack: Stack) -> None:
    """Harder than stopped: connections open, but nothing answers."""
    running = processes(stack)
    normal = round_that_is_stored(stack)
    before = last_event_id(stack)

    with stack.receiver_paused():
        started = time.monotonic()
        first = use_both_apps(stack)
        time.sleep(max(0.0, SECOND_ROUND_AFTER_SECONDS - (time.monotonic() - started)))
        second = use_both_apps(stack)
    pause = stack.pauses[-1]

    normal.show("normal")
    first.show("receiver paused")
    second.show("receiver paused, during retries")
    print(f"TIMES | paused for {(pause.ended - pause.began).total_seconds():.1f} s")
    assert (first.too_slow(), second.too_slow()) == ({}, {})
    # It really was silent, and every report waited for it: none was dropped, or stored twice.
    answers = app_reports(parse(stack.log("receiver", "--timestamps")), SAMPLE_APP)
    assert [report for report in answers if pause.began <= report.at <= pause.ended] == []
    reports = first.reports + second.reports
    assert len(events_after(stack, before, expected=reports)) == reports
    a_new_error_in_every_process_is_stored(stack)
    assert processes(stack) == running
