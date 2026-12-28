"""No fake PHI in any table, container log or Redis key, once everything has been sent (step 5, phase 5a).

It sends every case and every receiver fixture itself, so it doesn't depend on other tests. Known
gaps are left out: the contract can't stop them.
"""

import json
import re
from collections import Counter
from collections.abc import Mapping

import pytest
from direct import REPORTS, prepared
from places import Everything, read_everything
from sample import (
    CASES,
    CELERY_CASES,
    LOGGING_ROUTE,
    QUEUE_ROUTE,
    WEB_CASES,
    events_after,
    last_event_id,
    send,
)
from scan import CONTRACT, Finding, Value, fake_phi, find, secret
from stack import COUNTERS, DIRECT_APP, SAMPLE_APP, Stack, good_report

TABLES = {"apps", "app_keys", "issues", "events", "issue_hourly_counts", "audit_log", "audit_exports", "alert_rules",
          "alert_log", "django_migrations"}
LONG_RUNNING = {"receiver", "postgres", "redis", "broker", "sample-web", "sample-worker"}
KEYS_TABLE = "public.app_keys"
BUCKET = re.compile(r"omni-error-tracker:rate:v1:\d+\n(?:tokens\n[\d.e+-]+\nat\n[\d.e+-]+|"
                    r"at\n[\d.e+-]+\ntokens\n[\d.e+-]+)")


def expected_events() -> Counter[tuple[str, str | None, str | None]]:
    """What the sample app's cases should store, one by one: one lost can't be hidden by one sent twice."""
    return Counter((case["expect"]["error_type"], LOGGING_ROUTE if "log" in case["simulate"] else case["expect"]["route"],
                    case["expect"]["task"]) for case in CASES.values() if case["expect"]["reported"])


def expected_rises() -> dict[str, int]:
    answers = Counter(entry["code"] for entry in REPORTS.values())
    return {"scrubbed_count": answers[None], "invalid_report_count": answers["invalid_report"],
            "app_mismatch_count": answers["app_mismatch"], "events": answers[None]}


def direct_state(stack: Stack) -> dict[str, int]:
    with stack.admin() as admin:
        [(events,)] = admin.execute("""SELECT count(*) FROM events e JOIN apps a ON a.id = e.app_id
                                        WHERE a.name = %s""", [DIRECT_APP]).fetchall()
    return {**stack.counters(DIRECT_APP), "events": events}


def send_everything(stack: Stack) -> None:
    """Returns only once every report has arrived, and nothing besides."""
    newest, before = last_event_id(stack), direct_state(stack)
    for name, case in WEB_CASES.items():
        assert send(stack, name) == (200 if "log" in case["simulate"] else 500), name
    for name in CELERY_CASES:
        assert send(stack, name, page=QUEUE_ROUTE) == 200, name
    answers = {name: stack.post(prepared(name), key=stack.keys[DIRECT_APP]) for name in REPORTS}

    assert {name: (reply.status, reply.body["error"]) for name, reply in answers.items()} == {
        name: (entry["status"], entry["code"]) for name, entry in REPORTS.items()}
    expected = expected_events()
    arrived = events_after(stack, newest, expected=expected.total())
    assert Counter((event.error_type, event.route, event.task) for event in arrived) == expected
    after = direct_state(stack)
    assert {name: after[name] - before[name] for name in after} == expected_rises()
    assert stack.counters(SAMPLE_APP) == dict.fromkeys(COUNTERS, 0)


@pytest.fixture(scope="module")
def everything(stack: Stack) -> Everything:
    send_everything(stack)
    # A bucket expires 11 seconds after its last use, and Redis is read first.
    assert stack.post(good_report(), key=stack.keys[DIRECT_APP]).status == 202
    return read_everything(stack)


def key_hashes(everything: Everything) -> list[Value]:
    hashes = everything.tables[KEYS_TABLE]["key_hash"].split()
    return [secret(f"key hash #{number}", text) for number, text in enumerate(hashes, start=1)]


def findings(stack: Stack, everything: Everything) -> list[Finding]:
    """Every fake-PHI value, app key and secret of the run, in every place. The keys' hashes too,
    in every place but the table that is meant to hold them."""
    columns = {name for table in everything.tables.values() for name in table}
    values = [*fake_phi(may_be_stored=columns), *(secret(f"{app} key", key) for app, key in stack.keys.items()),
              *(secret(name, text) for name, text in stack.secrets.items())]
    places = everything.places()
    without_keys_table = {place: text for place, text in places.items() if not place.startswith(f"table {KEYS_TABLE},")}
    return find(values, places) + find(key_hashes(everything), without_keys_table)


def test_the_cases_are_the_ones_the_plan_counts() -> None:
    assert (expected_events().total(), expected_rises()) == (14, {
        "scrubbed_count": 15, "invalid_report_count": 19, "app_mismatch_count": 1, "events": 15})


def test_every_table_was_read(everything: Everything) -> None:
    """Named here as well as in the catalogue, so that a table can't drop out of both lists."""
    assert {f"public.{table}" for table in TABLES} == everything.tables.keys()
    assert everything.rows["public.events"] >= expected_events().total() + expected_rises()["events"]
    assert all(columns for columns in everything.tables.values())


def test_the_stored_frames_were_read(everything: Everything) -> None:
    frames = everything.tables["public.events"]["frames"]
    files = {frame["file"] for line in frames.splitlines() for frame in json.loads(line)}

    assert {"records/views.py", "records/tasks.py", "exports/tasks.py", "billing/services.py"} <= files


def test_every_container_was_read(stack: Stack, everything: Everything) -> None:
    read = {name.split()[0]: log for name, log in everything.containers.items()}

    assert read.keys() == LONG_RUNNING | {"certificates", "migrate", "secure-database", "keys"}
    assert all(read[service].strip() for service in LONG_RUNNING)
    assert "Applying errors.0001" in read["migrate"]


def test_the_trackers_redis_holds_buckets_and_nothing_else(everything: Everything) -> None:
    assert everything.redis
    assert [number for number, (key, value) in enumerate(everything.redis.items(), start=1)
            if not BUCKET.fullmatch(f"{key}\n{value}")] == []


def test_no_fake_phi_key_or_secret_is_anywhere(stack: Stack, everything: Everything) -> None:
    assert findings(stack, everything) == []


def test_the_scan_looks_for_every_value_the_contract_names(everything: Everything) -> None:
    """Column names may be stored, but leaving them out must not drop a fake-PHI value."""
    columns = {name for table in everything.tables.values() for name in table}
    listed = {value.text for value in fake_phi(may_be_stored=columns)}
    cases: Mapping = json.loads((CONTRACT / "fixtures/fake_phi/catcher_inputs.json").read_text(encoding="utf-8"))

    assert {text for case in cases["inputs"] for text in case["must_not_appear"]} <= listed
    assert len(key_hashes(everything)) == 2
