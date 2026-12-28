"""Both sample apps stop cleanly while the receiver is paused and reports are waiting (step 5, phase 6b).

The catcher gives its waiting reports 2 seconds at shutdown, so some may be lost. What must hold is that
the apps stop in time, that every process logs how many reports it couldn't send, and that none is
stored twice.
"""

import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from log_checks import SAMPLE_APP, Line, app_reports, parse, sample_lines
from sample import Event, events_after, last_event_id, requests_logged, visit
from stack import SAMPLE_SERVICES, Stack, Stopped

STOP_LIMIT_SECONDS = 10
PROCESSES = 2
READY_SECONDS = 5
# Each error differs from the rest, so each may be stored once at most. The first two of each app are
# held for half a second, so they need both of its processes. By path, and by task.
PAGES = {"slowly": ("ValueError", "fail_slowly"), "slowly-elsewhere": ("ValueError", "fail_slowly_elsewhere"),
         "value-error": ("ValueError", "fail"), "type-error": ("TypeError", "fail"),
         "while-paused": ("ValueError", "fail_while_paused")}
TASKS = ("fail_slowly", "fail_slowly_elsewhere", "nightly_sync", "manual_sync", "nightly_check")
RAISED = {"sample-web": {(None, *error) for error in PAGES.values()},
          "sample-worker": {(f"records.tasks.{task}",) for task in TASKS}}
FAILED_TASK = "ERROR celery.app.trace ValueError"
# Copied from the catcher's README and source, not imported, so a change to the text is noticed.
NOT_SENT = re.compile(r"WARNING omni_error_catcher Omni error catcher: ([1-9]\d*) report\(s\) not sent"
                      r" before shutdown\.")
# Celery prints this itself, not through a logger, when it is told to stop.
WARM_SHUTDOWN = "worker: Warm shutdown (MainProcess)"
# The line that shows each app was told to stop, so the lines read from then on really hold the stop.
TOLD_TO_STOP = {"sample-web": "[INFO] Handling signal: term", "sample-worker": WARM_SHUTDOWN}
# All that may be logged while stopping, besides NOT_SENT. The check after every test lets through a
# warning or error of the app's own, which would be a fault here.
STOPPING = re.compile(r"|\[INFO\] .*|INFO [\w.]+ -|" + re.escape(WARM_SHUTDOWN))


def raise_errors(stack: Stack) -> None:
    """Every error in PAGES and TASKS, once each. Returns when both apps have logged all of theirs."""
    address = stack.address("sample-web", 8000)  # once: each lookup takes time, and a pause is short
    pages = [f"/faults/{kind}/" for kind in PAGES]

    def status(path: str) -> int:
        [answer] = visit(stack, path, address=address)
        return answer.status

    with ThreadPoolExecutor(max_workers=PROCESSES) as pool:
        held = list(pool.map(status, pages[:PROCESSES]))
    assert held + [status(path) for path in pages[PROCESSES:]] == [500] * len(PAGES)
    assert [status(f"/tasks/{task}/") for task in TASKS] == [200] * len(TASKS)

    deadline = time.monotonic() + READY_SECONDS
    while (failed := sample_lines(stack.log("sample-worker")).count(FAILED_TASK)) < len(TASKS):
        assert time.monotonic() < deadline, f"{failed} of {len(TASKS)} tasks failed in {READY_SECONDS} s"
        time.sleep(0.05)


def every_process_is_waiting(stack: Stack) -> None:
    """Every process of both apps has a report on its way that the receiver hasn't answered. Between
    two attempts a catcher has no connection for about a second, so this may take more than one look."""
    deadline = time.monotonic() + READY_SECONDS
    while True:
        waiting = {service: len(stack.workers_connected_to(service, 8000)) for service in SAMPLE_SERVICES}
        if waiting == dict.fromkeys(SAMPLE_SERVICES, PROCESSES):
            return
        assert time.monotonic() < deadline, f"processes with a report waiting: {waiting}"
        time.sleep(0.1)


def unexpected(logged: list[str]) -> list[int]:
    """The numbers of the lines, because the text could be a leak."""
    return [number for number, line in enumerate(logged, start=1)
            if not (STOPPING.fullmatch(line) or NOT_SENT.fullmatch(line))]


def stopped_cleanly(stopped: dict[str, Stopped], asked: datetime) -> None:
    seconds = {service: (how.at - asked).total_seconds() for service, how in stopped.items()}
    assert {service: how.exit_code for service, how in stopped.items()} == dict.fromkeys(SAMPLE_SERVICES, 0), seconds
    assert {how.limit_seconds for how in stopped.values()} == {STOP_LIMIT_SECONDS}
    assert all(0 < each < STOP_LIMIT_SECONDS for each in seconds.values()), seconds


def lines_since(stack: Stack, service: str, since: datetime) -> list[str]:
    lines: list[Line] = parse(stack.log(service, "--timestamps"))
    return sample_lines("\n".join(line.text for line in lines if line.at >= since))


def stored_errors(events: list[Event]) -> dict[str, Counter[tuple[str | None, ...]]]:
    return {"sample-web": Counter((None, event.error_type, event.frames[0]["function"])
                                  for event in events if event.task is None),
            "sample-worker": Counter((event.task,) for event in events if event.task is not None)}


def not_sent(stack: Stack, service: str, logged: list[str]) -> list[int]:
    """How many reports each process says it couldn't send."""
    lines = [match for line in logged if (match := NOT_SENT.fullmatch(line))]
    for match in lines:
        stack.expect_line(service, match[0])
    return [int(match[1]) for match in lines]


def test_both_apps_stop_in_time_with_reports_waiting_and_none_is_stored_twice(
        stack: Stack, new_samples: None) -> None:
    before = last_event_id(stack)
    try:
        with stack.receiver_paused() as began:
            raise_errors(stack)
            every_process_is_waiting(stack)
            asked = datetime.now(UTC)
            stack.stop_samples()
            stopped = {service: stack.how_it_stopped(service) for service in SAMPLE_SERVICES}
            stopped_cleanly(stopped, asked)  # here, so that an app that was killed isn't reported as a long pause
        pause = stack.pauses[-1]
        stack.wait_until_quiet()
        answered = app_reports(parse(stack.log("receiver", "--timestamps")), SAMPLE_APP)
        sent = requests_logged(stack)
        logged = {service: lines_since(stack, service, asked) for service in SAMPLE_SERVICES}
    finally:
        stack.start_samples()  # the same containers, with the same logs
    stack.wait_until_quiet()
    stored = stored_errors(events_after(stack, before, expected=0))

    stack.expect_line("sample-worker", WARM_SHUTDOWN)
    counted = {service: not_sent(stack, service, logged[service]) for service in SAMPLE_SERVICES}
    for service in SAMPLE_SERVICES:
        show(service, stopped[service], asked, stored[service], counted[service])
    print(f"STOP | paused for {(pause.ended - pause.began).total_seconds():.1f} s")
    assert [report for report in answered if began <= report.at <= pause.ended] == []
    for service in SAMPLE_SERVICES:
        assert logged[service].count(TOLD_TO_STOP[service]) == 1
        assert unexpected(logged[service]) == [], f"lines {service} logged while stopping"
        # Each process speaks for itself. None was answered, so together they count every error raised.
        assert len(counted[service]) == PROCESSES
        assert sum(counted[service]) == len(RAISED[service])
        assert stored[service] <= Counter(RAISED[service])
    assert requests_logged(stack) == sent, "a report was sent again after the restart"


def show(service: str, how: Stopped, asked: datetime, stored: Counter[tuple[str | None, ...]],
         counted: list[int]) -> None:
    """A report being sent when the app stops may still arrive, so what is stored and what the app
    counted as not sent can add up to more than was raised."""
    raised = len(RAISED[service])
    print(f"STOP | {service} | exit code {how.exit_code} | {(how.at - asked).total_seconds():.1f} s | raised {raised}"
          f" | stored {stored.total()} | lost {raised - stored.total()} | logged as not sent {counted}")
