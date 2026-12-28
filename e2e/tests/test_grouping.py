"""Which errors become one issue, and a report that arrives twice (step 5, phase 4a)."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

import pytest
from log_checks import SAMPLE_APP, app_reports, parse
from sample import (
    ARRIVAL_SECONDS,
    SETTLE_SECONDS,
    Event,
    events_after,
    fail,
    issue_counts,
    last_event_id,
    queue,
    send,
)
from stack import DIRECT_APP, Stack, good_report

# Past the catcher's 5-second timeout and its first back-off (at most 1.25 seconds), so its second
# attempt is waiting too, and before that one times out at about 11 seconds.
RETRY_PAUSE_SECONDS = 8
IN_A_PATIENTS_PAGE = "resolved_url_with_query_string"


def risen(stack: Stack, before: dict[int, int], app: str = SAMPLE_APP) -> dict[int, int]:
    """How much each of the app's issues has gone up by, leaving out those that haven't."""
    return {issue: count - before.get(issue, 0) for issue, count in issue_counts(stack, app).items()
            if count != before.get(issue, 0)}


def run_tasks(stack: Stack, *names: str) -> list[Event]:
    before = last_event_id(stack)
    for name in names:
        assert queue(stack, name) == 200
    events = events_after(stack, before, expected=len(names))
    assert sorted(event.task for event in events) == sorted(f"records.tasks.{name}" for name in names)
    return events


def in_app(event: Event) -> list[tuple[str, str]]:
    return [(frame["file"], frame["function"]) for frame in event.frames if frame["in_app"]]


def test_one_error_raised_five_times_in_two_processes_is_one_issue(stack: Stack) -> None:
    before, counts = last_event_id(stack), issue_counts(stack)

    # Each request is held for half a second and a sync worker handles one at a time, so an
    # overlapping pair needs both workers.
    answers = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for overlapping in (2, 2, 1):
            answers += pool.map(lambda _: fail(stack, "slowly"), range(overlapping))

    assert [answer.status for answer in answers] == [500] * 5
    assert len({answer.process for answer in answers}) == 2
    events = events_after(stack, before, expected=5)
    assert len(events) == 5
    assert risen(stack, counts) == {events[0].issue: 5}


def test_another_error_type_or_function_is_another_issue(stack: Stack) -> None:
    before, counts = last_event_id(stack), issue_counts(stack)

    for kind in ("value-error", "type-error", "value-error-elsewhere"):
        assert fail(stack, kind).status == 500

    events = events_after(stack, before, expected=3)
    assert sorted((event.error_type, event.frames[0]["function"]) for event in events) == [
        ("TypeError", "fail"), ("ValueError", "fail"), ("ValueError", "fail_elsewhere")]
    assert risen(stack, counts) == {event.issue: 1 for event in events}
    assert len({event.issue for event in events}) == 3


def test_one_view_with_different_patients_in_its_url_is_one_issue(stack: Stack) -> None:
    patients = ("jane-testpatient", "sam-testpatient")
    before, counts = last_event_id(stack), issue_counts(stack)

    for patient in patients:
        assert send(stack, IN_A_PATIENTS_PAGE, path=f"/patients/{patient}/") == 500

    events = events_after(stack, before, expected=2)
    assert [event.route for event in events] == ["/patients/<name>/"] * 2
    assert not [patient for patient in patients if patient in json.dumps([asdict(event) for event in events])]
    assert risen(stack, counts) == {events[0].issue: 2}


def test_two_tasks_sharing_three_in_app_frames_are_one_issue(stack: Stack) -> None:
    counts = issue_counts(stack)

    first, second = run_tasks(stack, "nightly_sync", "manual_sync")

    assert in_app(first)[:3] == in_app(second)[:3]
    assert (len(in_app(first)), len(in_app(second))) == (4, 4)  # three shared, then the task's own
    assert risen(stack, counts) == {first.issue: 2}


def test_two_tasks_sharing_only_two_in_app_frames_are_two_issues(stack: Stack) -> None:
    """The third frame the fingerprint uses is then the task's own function (C4 in the plan)."""
    counts = issue_counts(stack)

    first, second = run_tasks(stack, "nightly_check", "manual_check")

    assert in_app(first)[:2] == in_app(second)[:2]
    assert (len(in_app(first)), len(in_app(second))) == (3, 3)
    assert first.issue != second.issue
    assert risen(stack, counts) == {first.issue: 1, second.issue: 1}


def test_a_report_the_catcher_sends_twice_is_stored_once(stack: Stack) -> None:
    """A real retry: the receiver is paused, so the catcher gives up on its first attempt."""
    before, counts = last_event_id(stack), issue_counts(stack)

    with stack.receiver_paused() as began:
        assert fail(stack, "while-paused").status == 500
        time.sleep(RETRY_PAUSE_SECONDS)

    def answers() -> list[int]:
        """Only what the receiver logged for sample-app after the pause began."""
        return [report.status for report in app_reports(parse(stack.log("receiver", "--timestamps")), SAMPLE_APP)
                if report.at > began]

    deadline = time.monotonic() + ARRIVAL_SECONDS
    while len(answers()) < 2 and time.monotonic() < deadline:
        time.sleep(0.1)
    time.sleep(SETTLE_SECONDS)
    assert len(answers()) >= 2
    assert set(answers()) == {202}
    [event] = events_after(stack, before, expected=1)
    assert risen(stack, counts) == {event.issue: 1}
    assert "omni_error_catcher" not in stack.log("sample-web")  # nothing was dropped


def test_one_report_posted_twice_is_stored_once(stack: Stack) -> None:
    report, counts = good_report(), issue_counts(stack, DIRECT_APP)

    assert [stack.post(report, key=stack.keys[DIRECT_APP]).status for _ in range(2)] == [202, 202]

    with stack.admin() as admin:
        [(issue,)] = admin.execute("SELECT issue_id FROM events WHERE event_id = %s", [report["event_id"]]).fetchall()
    assert risen(stack, counts, DIRECT_APP) == {issue: 1}


@pytest.mark.parametrize("path", ["/faults/unknown/", "/tasks/unknown/"])
def test_an_unknown_fault_or_task_is_refused(stack: Stack, path: str) -> None:
    """So a typing mistake in a test can't look like an error that was never sent."""
    assert send(stack, IN_A_PATIENTS_PAGE, path=path) == 404
