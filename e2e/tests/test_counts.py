"""The tracker's own checks on an out-of-date catcher's reports, and its counters (step 5, phase 4b)."""

from collections import Counter

import pytest
from direct import KEPT_FIELDS, REPORTS, fixture, prepared
from sample import CELERY_CASES, QUEUE_ROUTE, events_after, last_event_id, send
from stack import COUNTERS, DIRECT_APP, ENVIRONMENT, SAMPLE_APP, Stack, good_report

SEVERAL_FIELDS = "several_fields.json"
RECORD_NUMBER_AS_ID = "event_id_record_number.json"
NAME_AS_APP = "app_is_a_name.json"
UNKNOWN_TASK = "celery_task_name_holding_an_identifier"
# What each answer adds to the app's counters.
COUNTED_AS = {None: "scrubbed_count", "invalid_report": "invalid_report_count", "app_mismatch": "app_mismatch_count"}
NONE = dict.fromkeys(COUNTERS, 0)


def state(stack: Stack) -> dict[str, int]:
    """The direct app's counters, and how many events it has."""
    with stack.admin() as admin:
        row = admin.execute(f"""SELECT {', '.join(COUNTERS)}, (SELECT count(*) FROM events WHERE app_id = apps.id)
                                  FROM apps WHERE name = %s""", [DIRECT_APP]).fetchone()
    return dict(zip((*COUNTERS, "events"), row, strict=True))


def risen(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    return {name: count - before[name] for name, count in after.items() if count != before[name]}


def test_the_fixtures_are_the_ones_the_plan_counts() -> None:
    """Known gaps are left out: they are stored as they are, and the clean scan must find nothing."""
    assert Counter((entry["status"], entry["code"]) for entry in REPORTS.values()) == {
        (202, None): 15, (400, "invalid_report"): 19, (400, "app_mismatch"): 1}
    assert not [name for name, entry in REPORTS.items() if entry["known_gap"]]


@pytest.mark.parametrize("name", REPORTS)
def test_a_copy_changes_only_what_sending_it_needs(name: str) -> None:
    """So a refusal can only be for the fixture's own fault, and the fake PHI is still in the copy."""
    original, copy = fixture(name), prepared(name)
    own = {"app": DIRECT_APP, "environment": ENVIRONMENT, "event_id": copy["event_id"]}
    kept = {RECORD_NUMBER_AS_ID: {"event_id": "mrn00012345"}, NAME_AS_APP: {"app": "jane-testpatient"}}.get(name, {})

    assert copy == {**original, **own, **kept}
    assert (copy["event_id"] == original["event_id"]) is (name == RECORD_NUMBER_AS_ID)


def test_every_copy_has_its_own_event_id() -> None:
    names = [name for name in REPORTS if "event_id" not in KEPT_FIELDS.get(name, ())]
    ids = [prepared(name)["event_id"] for name in [*names, *names]]

    assert len(set(ids)) == 2 * len(names)


def test_every_fixture_gets_its_answer_and_is_counted_once(stack: Stack) -> None:
    """One at a time, reading the counters after each, so two faults can't cancel out."""
    seen, expected, before = {}, {}, state(stack)
    for name, entry in REPORTS.items():
        reply = stack.post(prepared(name), key=stack.keys[DIRECT_APP])
        after = state(stack)
        seen[name] = (reply.status, reply.body["error"], risen(before, after))
        before = after
        accepted = {"events": 1} if entry["status"] == 202 else {}
        expected[name] = (entry["status"], entry["code"], {COUNTED_AS[entry["code"]]: 1, **accepted})

    assert seen == expected


def test_a_duplicate_of_a_scrubbed_report_is_not_counted_again(stack: Stack) -> None:
    before, report = state(stack), prepared(SEVERAL_FIELDS)

    assert stack.post(report, key=stack.keys[DIRECT_APP]).status == 202
    assert risen(before, state(stack)) == {"scrubbed_count": 1, "events": 1}
    assert stack.post(report, key=stack.keys[DIRECT_APP]).status == 202
    assert risen(before, state(stack)) == {"scrubbed_count": 1, "events": 1}


def test_another_apps_name_counts_against_the_keys_own_app(stack: Stack) -> None:
    """The fixture's app doesn't exist, so it can't show a count going to the app a report names."""
    before = state(stack)

    reply = stack.post({**good_report(), "app": SAMPLE_APP}, key=stack.keys[DIRECT_APP])

    assert (reply.status, reply.body["error"]) == (400, "app_mismatch")
    assert risen(before, state(stack)) == {"app_mismatch_count": 1}
    assert stack.counters(SAMPLE_APP) == NONE


def test_a_clean_report_raises_no_counter(stack: Stack) -> None:
    before = state(stack)

    assert stack.post(good_report(), key=stack.keys[DIRECT_APP]).status == 202

    assert risen(before, state(stack)) == {"events": 1}


def test_the_sample_apps_counters_stay_at_zero(stack: Stack) -> None:
    """The catcher scrubs first, and its placeholder isn't scrubbed again. Neither do another app's
    reports count here, including one that gives its app as something else."""
    before = last_event_id(stack)
    assert send(stack, UNKNOWN_TASK, page=QUEUE_ROUTE) == 200
    [event] = events_after(stack, before, expected=1)
    assert event.task == CELERY_CASES[UNKNOWN_TASK]["expect"]["task"] == "UnknownTask"
    assert stack.post(prepared(NAME_AS_APP), key=stack.keys[DIRECT_APP]).status == 400

    assert stack.counters(SAMPLE_APP) == NONE
