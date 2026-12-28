"""The sample apps carry on as normal while the receiver is stopped or paused (step 5, phase 6a).

In each round both processes of both apps fail at the same moment, so every catcher is busy with a
report it can't deliver while the rest of the round is timed.
"""

import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from statistics import median

import pytest
from log_checks import SAMPLE_APP, app_reports, parse, sample_lines
from places import scan_then_recreate_samples
from sample import Answer, events_after, last_event_id, visit
from stack import SAMPLE_SERVICES, Stack

from conftest import check_logs

Address = tuple[str, int]
LIMIT_SECONDS = 1.0
# How much slower than normal the median may be, so that a short wait on the app's thread shows too.
SLOWER_SECONDS = 0.25
# Both sample apps run two processes, each with a catcher of its own.
PROCESSES = 2
REPEATS = 3
TASK_SECONDS = 15
DROP_SECONDS = 30
# Longer than the back-off between two drops (at most 6.25 seconds), so each process with more queued
# drops another report, which must not be logged.
SECOND_DROP_SECONDS = 8
# Past the catcher's 5-second timeout, so the second round meets the retries.
SECOND_ROUND_AFTER_SECONDS = 6.5
# Three 5-second timeouts and the shortest back-offs are 18.75 seconds. A longer pause could drop a report.
FIRST_DROP_SECONDS = 18.75
# Copied from the catcher's README and source, not imported, so a change to the text is noticed. A
# process warns at its first drop, so the count is 1, and then not again for 300 seconds.
DROPPED = "WARNING omni_error_catcher Omni error catcher dropped 1 report(s). Last answer from the receiver: none."
RECEIVED = "INFO celery.worker.strategy -"
SUCCEEDED, FAILED = "INFO celery.app.trace -", "ERROR celery.app.trace ValueError"
FAILED_PAGE = "ERROR django.request ValueError"
# How many of each a round has, and how many follow when the receiver is back.
ROUND_PAGES, ROUND_TASKS = PROCESSES + REPEATS, PROCESSES + 1


@dataclass(frozen=True)
class Round:
    # What was done, and how long each one took.
    seconds: dict[str, list[float]]
    # How many errors should have been reported.
    reports: int = ROUND_PAGES + ROUND_TASKS

    def show(self, name: str) -> None:
        for what, each in self.seconds.items():
            print(f"TIMES | {name} | {what} | n={len(each)} | median {median(each) * 1000:.0f} ms"
                  f" | slowest {max(each) * 1000:.0f} ms")

    def too_slow(self) -> dict[str, list[float]]:
        return {what: slow for what, each in self.seconds.items()
                if (slow := [seconds for seconds in each if seconds >= LIMIT_SECONDS])}

    def slower_than(self, normal: "Round") -> dict[str, float]:
        return {what: median(each) for what, each in self.seconds.items()
                if median(each) > median(normal.seconds[what]) + SLOWER_SECONDS}


def fail_in_every_process(stack: Stack, address: Address) -> list[Answer]:
    """Each request is held for half a second, so two at once need both of sample-web's workers."""
    answers = visit(stack, "/faults/slowly/", times=PROCESSES, address=address)
    assert [answer.status for answer in answers] == [500] * PROCESSES
    assert len({answer.process for answer in answers}) == PROCESSES
    return answers


def run_tasks(stack: Stack, address: Address, name: str, times: int, *, ends_with: str) -> tuple[float, list[float]]:
    """Queues a task `times` times at once. Returns the seconds from asking for the first to the worker
    finishing the last, so waiting in the broker counts, and the seconds each request to queue it took."""
    seen = len(parse(stack.log("sample-worker", "--timestamps")))
    answers = visit(stack, f"/tasks/{name}/", times=times, address=address)
    assert [answer.status for answer in answers] == [200] * times
    deadline = time.monotonic() + TASK_SECONDS
    while True:
        lines = parse(stack.log("sample-worker", "--timestamps"))[seen:]
        received = [line.at for line in lines if line.text == RECEIVED]
        finished = [line.at for line in lines if line.text == ends_with]
        if len(received) == len(finished) == times:
            asked = min(answer.sent for answer in answers)
            return (max(finished) - asked).total_seconds(), [answer.seconds for answer in answers]
        if time.monotonic() > deadline:
            pytest.fail(f"{name}: {len(finished)} of {times} tasks finished in {TASK_SECONDS} s")
        time.sleep(0.05)


def use_both_apps(stack: Stack) -> Round:
    """The held failures come first: from then on every process's catcher has something to send."""
    address = stack.address("sample-web", 8000)  # once: each lookup takes time, and a pause is short
    held = [answer.seconds for answer in fail_in_every_process(stack, address)]
    held_tasks, queued = run_tasks(stack, address, "fail_slowly", PROCESSES, ends_with=FAILED)
    pages = [answer for _ in range(REPEATS) for answer in visit(stack, "/patients/", address=address)]
    failures = [answer for _ in range(REPEATS) for answer in visit(stack, "/faults/value-error/", address=address)]
    assert [answer.status for answer in pages + failures] == [200] * REPEATS + [500] * REPEATS
    # If a failed task still held its process, these would be received but not finished.
    tasks = [run_tasks(stack, address, "succeed", 1, ends_with=SUCCEEDED) for _ in range(REPEATS)]
    failed_task, queued_last = run_tasks(stack, address, "nightly_check", 1, ends_with=FAILED)
    queued += [seconds for _, each in tasks for seconds in each] + queued_last
    return Round({"normal page": [answer.seconds for answer in pages],
                  "failing page": [answer.seconds for answer in failures],
                  "failing page held 500 ms": held,
                  "page that queues a task": queued,
                  "normal task": [seconds for seconds, _ in tasks], "failing task": [failed_task],
                  "two failing tasks held 500 ms": [held_tasks]})


def normal_round(stack: Stack) -> Round:
    """With the receiver up. A round before it isn't measured: in a new container the first task also
    waits for the app to connect to its broker, which has nothing to do with the receiver."""
    before = last_event_id(stack)
    warm_up, normal = use_both_apps(stack), use_both_apps(stack)
    reports = warm_up.reports + normal.reports
    assert len(events_after(stack, before, expected=reports)) == reports
    assert normal.too_slow() == {}
    return normal


def a_new_error_in_every_process_is_stored(stack: Stack) -> None:
    """Every process's, because each has a sender thread of its own that must have survived."""
    before, address = last_event_id(stack), stack.address("sample-web", 8000)
    fail_in_every_process(stack, address)
    run_tasks(stack, address, "fail_slowly", PROCESSES, ends_with=FAILED)

    events = events_after(stack, before, expected=2 * PROCESSES)

    assert Counter((event.error_type, event.task) for event in events) == {
        ("ValueError", None): PROCESSES, ("ValueError", "records.tasks.fail_slowly"): PROCESSES}


def warnings_and_errors(stack: Stack) -> dict[str, Counter[str]]:
    """Every line above INFO. The check after each test lets any error of the app's own pass."""
    return {service: Counter(line for line in sample_lines(stack.log(service))
                             if line and not line.startswith(("INFO ", "[INFO] "))) for service in SAMPLE_SERVICES}


def only_these_were_logged(stack: Stack, before: dict[str, Counter[str]], *, rounds: int, dropped: int) -> None:
    """The errors the tests raised, once each, and `dropped` warnings in each app: nothing else, such as
    an error the outage caused."""
    expected = {"sample-web": Counter({FAILED_PAGE: rounds * ROUND_PAGES + PROCESSES, DROPPED: dropped}),
                "sample-worker": Counter({FAILED: rounds * ROUND_TASKS + PROCESSES, DROPPED: dropped})}
    logged = warnings_and_errors(stack)
    assert {service: logged[service] - before[service] for service in SAMPLE_SERVICES} == {
        service: +lines for service, lines in expected.items()}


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
    running, logged = processes(stack), warnings_and_errors(stack)
    normal = normal_round(stack)

    with stack.receiver_stopped():
        stopped = use_both_apps(stack)
        for service in SAMPLE_SERVICES:
            for _ in range(PROCESSES):
                stack.expect_line(service, DROPPED)

        def dropped() -> dict[str, int]:
            return {service: sample_lines(stack.log(service)).count(DROPPED) for service in SAMPLE_SERVICES}

        wait_for(lambda: min(dropped().values()) >= PROCESSES, DROP_SECONDS)
        assert dropped() == dict.fromkeys(SAMPLE_SERVICES, PROCESSES)
        time.sleep(SECOND_DROP_SECONDS)
        assert dropped() == dict.fromkeys(SAMPLE_SERVICES, PROCESSES)

    normal.show("normal")
    stopped.show("receiver stopped")
    assert (stopped.too_slow(), stopped.slower_than(normal)) == ({}, {})
    stack.wait_until_quiet()  # what was still queued has arrived, so it can't pass for a new error
    a_new_error_in_every_process_is_stored(stack)
    assert processes(stack) == running
    only_these_were_logged(stack, logged, rounds=3, dropped=PROCESSES)


def test_both_apps_carry_on_while_the_receiver_is_paused(stack: Stack) -> None:
    """Harder than stopped: connections open, but nothing answers."""
    running, logged = processes(stack), warnings_and_errors(stack)
    normal = normal_round(stack)
    before = last_event_id(stack)

    with stack.receiver_paused():
        started = time.monotonic()
        first = use_both_apps(stack)
        time.sleep(max(0.0, SECOND_ROUND_AFTER_SECONDS - (time.monotonic() - started)))
        second = use_both_apps(stack)
    pause = stack.pauses[-1]
    paused_seconds = (pause.ended - pause.began).total_seconds()

    normal.show("normal")
    first.show("receiver paused")
    second.show("receiver paused, during retries")
    print(f"TIMES | paused for {paused_seconds:.1f} s")
    assert paused_seconds < FIRST_DROP_SECONDS, "this machine was too slow to judge the pause: a report may be dropped"
    for during in (first, second):
        assert (during.too_slow(), during.slower_than(normal)) == ({}, {})
    # It really was silent. Every report was then stored, once.
    answers = app_reports(parse(stack.log("receiver", "--timestamps")), SAMPLE_APP)
    assert [report for report in answers if pause.began <= report.at <= pause.ended] == []
    reports = first.reports + second.reports
    assert len(events_after(stack, before, expected=reports)) == reports
    a_new_error_in_every_process_is_stored(stack)
    assert processes(stack) == running
    only_these_were_logged(stack, logged, rounds=4, dropped=0)
