"""The scan's text matching. No Docker: each test gives the scan a piece of text."""

import json
from datetime import date
from urllib.parse import quote

import pytest
from scan import (
    FIXTURES,
    GENERIC_FIELD_NAMES,
    Value,
    date_value,
    fake_phi,
    find,
    secret,
)

SSN = "000-12-3456"
NAME = "Jane Testpatient"
PHONE = "202-555-0147"
INPUTS = json.loads((FIXTURES / "fake_phi/catcher_inputs.json").read_text(encoding="utf-8"))["inputs"]
RECEIVER_FILES = [entry for entry in json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))["payloads"]
                  if entry["file"].startswith("fake_phi/receiver/")]
# What the containers and tables hold on a clean run.
CLEAN = """
report status=202 code=- key_id=1 app=sample-app latency_ms=12 request_id=3f2b8c1e-5d47-4a9b-8e60-1c7d9f0a2b34
[2026-12-22 12:00:00 +0000] [7] [INFO] Listening at: http://0.0.0.0:8000 (7)
LOG:  database system is ready to accept connections for user "tracker_receiver"
Omni error catcher dropped 3 report(s). Last answer from the receiver: none.
{"error_type": "ValueError", "route": "/patients/<name>/", "task": "records.tasks.send_reminder"}
{"file": "records/views.py", "function": "patient_detail", "line": 41, "in_app": true}
{"file": "<redacted>", "function": "<redacted>", "received_at": "2026-12-22T12:00:00.000123+00:00"}
"""


def labels(text: str, values: list[Value] | None = None) -> set[str]:
    return {finding.label for finding in find(values or fake_phi(), {"place": text})}


def strings_in(value: object) -> set[str]:
    """Every string in a JSON value, field names included."""
    if isinstance(value, dict):
        return set(value) | strings_in(list(value.values()))
    if isinstance(value, list):
        return {text for child in value for text in strings_in(child)}
    return {value} if isinstance(value, str) else set()


def found(value: str, text: str) -> bool:
    return bool(find([Value("planted", value)], {"place": text}))


@pytest.mark.parametrize("text", [
    "No record for Jane Testpatient",
    "no record for JANE TESTPATIENT",
    "/patients/Jane%20Testpatient/",
    "/patients/Jane%2520Testpatient/",
    "q=Jane+Testpatient",
    json.dumps({"frames": [{"function": "handle_Jane_Testpatient"}]}),
    r'{"display_name": "\u004aane Testpatient"}',
    "jane.testpatient",
    "jane-testpatient",
    "JaneTestpatient",
], ids=["plain", "case", "url", "url twice", "form", "json", "json escape", "dot", "hyphen", "joined"])
def test_finds_a_name_in_every_form(text: str) -> None:
    assert found(NAME, text)


@pytest.mark.parametrize("text", ["000-12-3456", "000_12_3456", "000 12 3456", "000/12/3456", "000.12.3456",
                                  "000123456", "000%2D12%2D3456", "run_000_12_3456", "x000-12-3456y"])
def test_finds_an_ssn_with_any_separator(text: str) -> None:
    assert found(SSN, f"before {text} after")


@pytest.mark.parametrize("text", ["202-555-0147", "(202) 555-0147", "(202)555-0147", "2025550147", "+1.202.555.0147",
                                  "+12025550147", "12025550147"])
def test_finds_a_phone_number_with_any_separator(text: str) -> None:
    assert found(PHONE, f"before {text} after")


@pytest.mark.parametrize("text", ["1000-12-3456", "000-12-34567", "9000123456", "000\n12\n3456", "000-13-3456"])
def test_other_numbers_are_not_the_ssn(text: str) -> None:
    assert not found(SSN, text)


@pytest.mark.parametrize("text", [json.dumps("Jane\nTestpatient"), repr("Jane\tTestpatient"), "Jane%5CnTestpatient",
                                  json.dumps(json.dumps("Jane\r\nTestpatient"))])
def test_finds_a_name_split_by_an_escaped_line_break_or_tab(text: str) -> None:
    """As JSON and Python's repr write them. A real line break still separates values."""
    assert found(NAME, text)
    assert not found(NAME, "Jane\nTestpatient")


def test_a_longer_number_is_not_the_phone_number() -> None:
    assert not found(PHONE, "22025550147")
    assert not found(PHONE, "912025550147")


def test_a_url_holding_a_record_number_is_found_without_its_outer_slashes() -> None:
    """A number too short to look for alone still counts next to the word before it."""
    [route] = [json.loads((FIXTURES / entry["file"]).read_text(encoding="utf-8"))["route"] for entry in RECEIVER_FILES
               if entry["file"].endswith("/route_numeric_id.json")]

    for text in (route, route.rstrip("/"), route.strip("/")):
        assert labels(f"x {text} x")


@pytest.mark.parametrize("text", [
    "01/01/1980", "1/1/1980", "01-01-1980", "1.1.1980", "01_01_1980", "01011980", "01/01/80", "01%2F01%2F1980",
    "1980-1-1", "19800101", "datetime.date(1980, 1, 1)", "datetime.datetime(1980, 1, 1, 0, 0)",
    "January 1, 1980", "JANUARY 01 1980", "Jan. 1st, 1980", "Jan 1 1980", "January_1_1980",
    "1 January 1980", "1st of January 1980", "01-Jan-1980", "01JAN1980", "1-Jan-80", "1980-Jan-01",
    "Tue Jan  1 00:00:00 1980",
])
def test_finds_the_fixtures_birth_date_in_every_common_form(text: str) -> None:
    assert labels(f"dob={text}, seen")


@pytest.mark.parametrize("text", [
    "2026-01-01T00:00:00.123456+00:00", "[2026-01-01 00:00:00 +0000] [1980]", "2026-01-01 1980 bytes",
    "2026-12-28 17:01:01 1980 bytes", "[01/Jan/2026:19:80:01 +0000]", "Thu Jan  1 19:08:00 2026",
    "Jan  1 2026 19:08:00", "01 Jan 2026 00:00:00.1980", "1:M 01 Jan 2026 01:01:19.801 * Ready",
    "01/02/1980", "11/01/1980", "01/11/1980", "01/01/19801", "2 January 1980", "11 January 1980", "January 1980",
    "port 1980", "10.1.1.1980",
])
def test_an_ordinary_timestamp_or_another_date_is_not_the_birth_date(text: str) -> None:
    assert not labels(f"at {text} end")


def test_day_first_and_month_first_are_both_tried() -> None:
    """The fixtures' own date reads the same both ways, so it can't show this."""
    born = [date_value("born", date(1975, 3, 14))]

    for text in ("03/14/1975", "14/03/1975", "3/14/75", "14.3.1975", "March 14th, 1975", "14 Mar 1975", "14031975"):
        assert labels(text, born), text
    for text in ("03/15/1975", "1975-14-03", "04/14/1975"):
        assert not labels(text, born), text


def test_slashes_at_the_ends_of_a_value_count() -> None:
    assert found("/home/", "File /home/someone/app.py")
    assert not found("/home/", "home page")


def test_clean_text_gives_nothing() -> None:
    assert labels(CLEAN) == set()


@pytest.mark.parametrize("item", INPUTS, ids=lambda item: item["name"])
def test_every_catcher_input_is_covered(item: dict) -> None:
    assert item["must_not_appear"]
    for text in item["must_not_appear"]:
        assert labels(f"log line: {text} end"), item["name"]


@pytest.mark.parametrize("entry", [entry for entry in RECEIVER_FILES if not entry["known_gap"]],
                         ids=lambda entry: entry["file"].rpartition("/")[2])
def test_every_receiver_fixture_is_covered(entry: dict) -> None:
    """The report as sent must be recognised, so storing or logging it whole would be caught."""
    assert labels((FIXTURES / entry["file"]).read_text(encoding="utf-8"))
    for pointer in entry["after_scrub"] or {}:
        report = json.loads((FIXTURES / entry["file"]).read_text(encoding="utf-8"))
        for part in pointer.strip("/").split("/"):
            report = report[int(part)] if isinstance(report, list) else report[part]
        assert labels(f"x {report} x"), pointer


@pytest.mark.parametrize("entry", [entry for entry in RECEIVER_FILES if entry["status"] != 202],
                         ids=lambda entry: entry["file"].rpartition("/")[2])
def test_every_value_a_rejected_fixture_adds_is_looked_for(entry: dict) -> None:
    """Each one by itself, so that one going missing isn't hidden by another in the same file.

    Worked out without scan.py's own rules: whatever the good report doesn't have.
    """
    good = strings_in(json.loads((FIXTURES / "good/request.json").read_text(encoding="utf-8")))
    sent = strings_in(json.loads((FIXTURES / entry["file"]).read_text(encoding="utf-8")))
    added = sent - good - GENERIC_FIELD_NAMES

    assert added
    assert added <= {value.text for value in fake_phi()}


def test_an_identifier_is_found_without_the_path_around_it() -> None:
    """A record number or UUID from a real URL counts on its own, not only as the whole URL."""
    assert labels("id=mrn00012345")
    assert labels("id=7c9e6679-7425-40de-944b-e07fc1f90ae7")


def test_known_gaps_are_not_looked_for() -> None:
    """Names the contract can't catch are never sent in the clean run, so they aren't listed."""
    listed = {value.label for value in fake_phi()}
    assert not any("gap_" in label for label in listed)


def test_a_field_name_counts_unless_it_is_an_ordinary_word() -> None:
    assert labels("rejected field X-Patient-Name")
    for word in GENERIC_FIELD_NAMES:
        assert not labels(f"the {word} was refused"), word


def test_values_that_may_be_stored_are_left_out() -> None:
    texts = {value.text for value in fake_phi()}
    assert len(texts) >= 40
    assert not texts & {"sample-app", "production", "ValueError", "billing/views.py", "/invoices/<id>/"}


def test_a_secret_is_matched_exactly() -> None:
    key = "oek_" + "Ab-_" * 10 + "xyz"
    assert find([secret("app key", key)], {"receiver log": f"key {key}"})
    assert find([secret("app key", key)], {"receiver log": f"key {quote(key)}"})
    assert not find([secret("app key", key)], {"receiver log": f"key {key.lower()}"})


def test_an_empty_value_is_refused() -> None:
    """An empty value would match everything, or be dropped without notice."""
    for text in ("", "  ", "--"):
        with pytest.raises(ValueError, match="nothing to look for"):
            Value("planted", text)


def test_scanning_without_values_or_places_is_an_error() -> None:
    """A scan that looked for nothing, or in nothing, must not pass as clean."""
    with pytest.raises(ValueError, match="no values"):
        find([], {"place": "text"})
    with pytest.raises(ValueError, match="no places"):
        find(fake_phi(), {})


def test_a_finding_shows_only_its_place_and_label() -> None:
    value = Value("planted SSN", SSN)
    findings = find([value], {"table apps": f"secret text {SSN}", "log": "clean"})
    assert [(finding.place, finding.label) for finding in findings] == [("table apps", "planted SSN")]
    for shown in (str(findings), repr(findings), str(value), repr(value)):
        assert SSN not in shown and "secret text" not in shown


def test_labels_hold_no_fake_phi() -> None:
    values = fake_phi()
    assert find(values, {"labels": "\n".join(value.label for value in values)}) == []
