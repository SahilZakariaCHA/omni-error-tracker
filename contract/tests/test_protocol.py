import json
import re

from jsonschema import Draft202012Validator

from contract_files import FIXTURES, Json, hash_input, outcome, scrub_changes


def all_requests(http_cases: Json) -> list[Json]:
    return [request for case in http_cases["cases"] for request in case["requests"]]


def is_plain(request: Json, http_cases: Json) -> bool:
    """True if only the body and key decide the result."""
    return request["key"] in http_cases["keys"] and set(request) == {"key", "payload", "expect"}


def test_limits_match_the_schema(protocol: Json, schema: Json) -> None:
    assert protocol["key_header"] == "X-Omni-Error-Key"
    assert protocol["max_body_bytes"] == 32_768
    assert protocol["max_frames"] == schema["properties"]["frames"]["maxItems"] == 50


def test_fingerprint_ignores_event_id_and_task(protocol: Json) -> None:
    assert protocol["fingerprint"]["max_frames"] == 3
    assert {"event_id", "task", "line"} <= set(protocol["fingerprint"]["excluded_fields"])


def test_duplicates_are_matched_within_one_app_and_environment(protocol: Json) -> None:
    assert protocol["duplicates"]["unique_on"] == ["app", "environment", "event_id"]
    assert set(protocol["key_scope"]) < set(protocol["duplicates"]["unique_on"])


def test_scrub_placeholders_are_valid_reports(
    protocol: Json, report_validator: Draft202012Validator,
) -> None:
    report = json.loads((FIXTURES / "good/celery_task.json").read_bytes())
    marks = protocol["scrub"]["placeholders"]
    frame = {**report["frames"][0], "file": marks["file"], "function": marks["function"]}
    replaced = {
        **report,
        **{name: marks[name] for name in ("error_type", "task", "route")},
        "frames": [frame],
    }
    assert report_validator.is_valid(replaced)
    assert scrub_changes(replaced, protocol["scrub"]) == {}


def test_scrubbed_reports_are_recorded_by_the_receiver_only(protocol: Json, schema: Json) -> None:
    recording = protocol["scrub"]["recording"]
    assert recording["event_flag"] == "scrubbed"
    assert recording["app_counter"] == "scrubbed_count"
    assert recording["count_per"] == "report"
    assert recording["count_duplicates"] is False
    assert recording["event_flag"] not in schema["properties"]


def test_every_scrub_rule_compiles_and_names_known_fields(protocol: Json) -> None:
    for rule in protocol["scrub"]["rules"]:
        re.compile(rule["pattern"])
        assert set(rule["fields"]) <= set(protocol["scrub"]["placeholders"])


def test_every_response_has_an_http_case(protocol: Json, http_cases: Json) -> None:
    declared = {(item["status"], item["code"]) for item in protocol["responses"]}
    used = {
        (request["expect"]["status"], request["expect"]["code"])
        for request in all_requests(http_cases)
    }
    assert used == declared


def test_database_outage_starts_at_a_declared_check(protocol: Json) -> None:
    outage = protocol["database_unavailable"]
    assert outage["from_check"] in {check["check"] for check in protocol["check_order"]}
    assert (outage["status"], outage["code"]) == (503, "unavailable")


def test_check_order_uses_only_declared_codes(protocol: Json) -> None:
    declared = {item["code"] for item in protocol["responses"]}
    assert {check["code"] for check in protocol["check_order"]} <= declared


def test_http_cases_refer_to_real_payloads_and_key_states(http_cases: Json) -> None:
    states = set(http_cases["keys"]) | set(http_cases["rejected_key_states"])
    for request in all_requests(http_cases):
        assert (FIXTURES / request["payload"]).is_file()
        assert request["key"] in states


def test_rate_limited_case_expects_retry_after(http_cases: Json) -> None:
    limited = [r for r in all_requests(http_cases) if r["expect"]["status"] == 429]
    assert limited
    assert all(r["expect"]["headers"] == ["Retry-After"] for r in limited)


def test_plain_http_cases_agree_with_the_payload(
    http_cases: Json, protocol: Json, report_validator: Draft202012Validator,
) -> None:
    plain = [r for r in all_requests(http_cases) if is_plain(r, http_cases)]
    assert plain
    for request in plain:
        raw = (FIXTURES / request["payload"]).read_bytes()
        key = http_cases["keys"][request["key"]]
        expected = (request["expect"]["status"], request["expect"]["code"])
        assert outcome(raw, key, protocol, report_validator) == expected


def test_sequences_expect_the_right_stored_counts(http_cases: Json, protocol: Json) -> None:
    """Replays accepted requests with the duplicate and scrub-count rules."""
    sequences = [case for case in http_cases["cases"] if "stored" in case]
    assert sequences
    for case in sequences:
        seen, issues, events, scrubbed = set(), set(), 0, {}
        for request in case["requests"]:
            if request["expect"]["status"] != 202:
                continue
            report = json.loads((FIXTURES / request["payload"]).read_bytes())
            identity = tuple(report.get(name) for name in protocol["duplicates"]["unique_on"])
            if "event_id" in report and identity in seen:
                continue
            seen = seen | {identity}
            events += 1
            text = hash_input(report["error_type"], report["frames"], protocol["fingerprint"])
            issues = issues | {(report["app"], report["environment"], text)}
            hit = bool(scrub_changes(report, protocol["scrub"]))
            scrubbed = {**scrubbed, report["app"]: scrubbed.get(report["app"], 0) + hit}
        assert case["stored"]["events"] == events, case["name"]
        assert case["stored"]["issues"] == len(issues), case["name"]
        assert case["stored"]["scrubbed_count"] == scrubbed, case["name"]
