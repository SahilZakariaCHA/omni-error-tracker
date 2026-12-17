"""Every payload file must behave exactly as fixtures/manifest.json says."""

import json
import re

import pytest
from jsonschema import Draft202012Validator

from contract_files import (
    FIXTURES,
    PAYLOAD_FOLDERS,
    InvalidJson,
    Json,
    outcome,
    parse_strict,
    scrub_changes,
)

ENTRY_FIELDS = {
    "file", "status", "code", "schema_valid", "caught_by", "after_scrub", "scrubbed",
    "known_gap", "purpose",
}
LARGEST_VALID_REPORT_BYTES = 20_139
SEPARATOR = r"[-_./()]{1,2}"


def manifest_entries() -> list[Json]:
    path = FIXTURES / "manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))["payloads"] if path.exists() else []


every_payload = pytest.mark.parametrize("entry", manifest_entries(), ids=lambda e: e["file"])


def read(entry: Json) -> bytes:
    return (FIXTURES / entry["file"]).read_bytes()


def test_manifest_lists_every_payload_once(manifest: Json) -> None:
    listed = [entry["file"] for entry in manifest["payloads"]]
    on_disk = {
        path.relative_to(FIXTURES).as_posix()
        for folder in PAYLOAD_FOLDERS
        for path in (FIXTURES / folder).iterdir()
    }
    assert len(listed) == len(set(listed))
    assert set(listed) == on_disk


@every_payload
def test_entry_is_complete(entry: Json) -> None:
    assert set(entry) - {"key"} == ENTRY_FIELDS
    assert entry["purpose"]


@every_payload
def test_schema_result(
    entry: Json, report_validator: Draft202012Validator, protocol: Json,
) -> None:
    try:
        actual = report_validator.is_valid(parse_strict(read(entry), protocol["max_json_depth"]))
    except InvalidJson:
        actual = None
    assert actual is entry["schema_valid"]


@every_payload
def test_status_and_code(
    entry: Json, manifest: Json, protocol: Json, report_validator: Draft202012Validator,
) -> None:
    key = entry.get("key", manifest["default_key"])
    expected = (entry["status"], entry["code"])
    assert outcome(read(entry), key, protocol, report_validator) == expected


@every_payload
def test_scrub_result(entry: Json, protocol: Json, report_validator: Draft202012Validator) -> None:
    if entry["status"] != 202:
        assert entry["after_scrub"] is None and entry["scrubbed"] is None
        return
    report = json.loads(read(entry))
    changes = scrub_changes(report, protocol["scrub"])
    assert changes == entry["after_scrub"]
    assert entry["scrubbed"] is bool(changes)
    assert (entry["caught_by"] == "scrubber") is bool(changes)


def test_known_gaps_are_accepted_unscrubbed(manifest: Json) -> None:
    gaps = [entry for entry in manifest["payloads"] if entry["known_gap"]]
    assert gaps
    assert all(entry["status"] == 202 and entry["scrubbed"] is False for entry in gaps)
    assert all(entry["caught_by"] in ("catcher_only", "nothing") for entry in gaps)


def test_largest_valid_report_fits(
    report_validator: Draft202012Validator, protocol: Json, schema: Json,
) -> None:
    raw = (FIXTURES / "good/largest_valid.json").read_bytes()
    report = json.loads(raw)
    assert len(raw) == LARGEST_VALID_REPORT_BYTES < protocol["max_body_bytes"]
    assert len(report["frames"]) == schema["properties"]["frames"]["maxItems"]
    assert all(
        len(report[name]) == rule["maxLength"]
        for name, rule in schema["properties"].items()
        if "maxLength" in rule
    )


def test_boundary_files_have_exact_sizes(protocol: Json) -> None:
    limit = protocol["max_body_bytes"]
    assert (FIXTURES / "oversized/at_limit.json").stat().st_size == limit
    assert (FIXTURES / "oversized/one_byte_over.json").stat().st_size == limit + 1


def test_fixtures_use_only_fake_identifiers() -> None:
    text = "\n".join(
        path.read_bytes().decode("utf-8", "replace")
        for path in FIXTURES.rglob("*")
        if path.is_file()
    )
    ssns = re.findall(
        rf"(?<![0-9])([0-9]{{3}}){SEPARATOR}[0-9]{{2}}{SEPARATOR}[0-9]{{4}}(?![0-9])", text
    )
    phones = re.findall(
        rf"(?<![0-9])[0-9]{{3}}{SEPARATOR}([0-9]{{3}}{SEPARATOR}[0-9]{{4}})(?![0-9])", text
    )
    domains = re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", text)
    assert ssns and set(ssns) == {"000"}
    assert phones and all(re.fullmatch(r"555[-_.]01[0-9]{2}", phone) for phone in phones)
    assert domains and set(domains) == {"example.com"}
