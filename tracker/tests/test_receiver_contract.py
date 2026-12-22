"""The receiver's contract checks, against every committed contract fixture (no database)."""

import json
import shutil
from pathlib import Path

import pytest
from django.conf import settings

from receiver import contract as contract_module
from receiver.contract import Contract, InvalidJson

V1 = Path(settings.CONTRACT_V1_DIR)
FIXTURES = V1 / "fixtures"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
PAYLOADS = MANIFEST["payloads"]
DEFAULT_KEY = MANIFEST["default_key"]
FINGERPRINTS = json.loads((FIXTURES / "fingerprint" / "vectors.json").read_text(encoding="utf-8"))
TRUNCATION = json.loads((FIXTURES / "truncation" / "vectors.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def contract() -> Contract:
    return contract_module.load(V1)


def payload_id(entry: dict) -> str:
    return ("KNOWN-GAP " if entry["known_gap"] else "") + entry["file"]


def raw(entry: dict) -> bytes:
    return (FIXTURES / entry["file"]).read_bytes()


def expand(frame_runs: list[dict]) -> list[dict]:
    return [frame for run in frame_runs for _ in range(run["repeat"]) for frame in run["frames"]]


def outcome(contract: Contract, body: bytes, key: dict) -> tuple[int, str | None]:
    """The answer for a body sent with a valid key and correct headers, in the contract's order."""
    if len(body) > contract.max_body_bytes:
        return 413, "report_too_large"
    try:
        report = contract.parse(body)
    except InvalidJson:
        return 400, "invalid_json"
    if not contract.is_valid(report):
        return 400, "invalid_report"
    if (report["app"], report["environment"]) != (key["app"], key["environment"]):
        return 400, "app_mismatch"
    return 202, None


def pointer_set(report: dict, pointer: str, value) -> dict:
    """A copy of report with the value at a JSON pointer replaced."""
    copy = json.loads(json.dumps(report))
    parts = pointer.lstrip("/").split("/")
    target = copy
    for part in parts[:-1]:
        target = target[int(part)] if isinstance(target, list) else target[part]
    target[int(parts[-1]) if isinstance(target, list) else parts[-1]] = value
    return copy


# Every manifest payload: status and code.

@pytest.mark.parametrize("entry", PAYLOADS, ids=payload_id)
def test_every_payload_gets_its_expected_answer(contract: Contract, entry: dict) -> None:
    assert outcome(contract, raw(entry), entry.get("key", DEFAULT_KEY)) == (entry["status"], entry["code"])


@pytest.mark.parametrize("entry", [e for e in PAYLOADS if e["schema_valid"] is not None], ids=payload_id)
def test_schema_result_matches_the_manifest(contract: Contract, entry: dict) -> None:
    report = contract.parse(raw(entry))
    assert contract.validator.is_valid(report) is entry["schema_valid"]


# Scrubbing.

STORED = [e for e in PAYLOADS if e["status"] == 202]


@pytest.mark.parametrize("entry", STORED, ids=payload_id)
def test_scrubbing_matches_after_scrub(contract: Contract, entry: dict) -> None:
    report = contract.parse(raw(entry))
    expected = report
    for pointer, value in entry["after_scrub"].items():
        expected = pointer_set(expected, pointer, value)
    scrubbed, changed = contract.scrub(report)
    assert scrubbed == expected
    assert changed is entry["scrubbed"]


@pytest.mark.parametrize("entry", [e for e in STORED if e["known_gap"]], ids=payload_id)
def test_known_gaps_pass_through_unchanged(contract: Contract, entry: dict) -> None:
    """Not protection: these show what scrubbing can't catch (contract README)."""
    report = contract.parse(raw(entry))
    assert contract.scrub(report) == (report, False)


def test_scrubbing_leaves_the_given_report_alone(contract: Contract) -> None:
    report = contract.parse((FIXTURES / "fake_phi/receiver/several_fields.json").read_bytes())
    before = json.dumps(report, sort_keys=True)
    scrubbed, changed = contract.scrub(report)
    assert changed
    assert json.dumps(report, sort_keys=True) == before
    assert scrubbed is not report and scrubbed["frames"] is not report["frames"]


def test_placeholders_already_present_are_not_counted(contract: Contract) -> None:
    report = contract.parse((FIXTURES / "good/redacted_by_catcher.json").read_bytes())
    assert contract.scrub(report) == (report, False)


# Fingerprint.

VECTORS = {vector["name"]: vector for vector in FINGERPRINTS["vectors"]}


def vector_report(vector: dict) -> dict:
    report = {name: value for name, value in vector["report"].items() if name != "frame_runs"}
    return {**report, "frames": expand(vector["report"]["frame_runs"])}


@pytest.mark.parametrize("vector", FINGERPRINTS["vectors"], ids=lambda vector: vector["name"])
def test_fingerprint_vectors(contract: Contract, vector: dict) -> None:
    report = vector_report(vector)
    assert contract.hash_input(report) == vector["hash_input"]
    assert contract.fingerprint(report) == vector["fingerprint"]


@pytest.mark.parametrize("pair", FINGERPRINTS["pairs"], ids=lambda pair: f"{pair['a']}-{pair['b']}")
def test_fingerprint_pairs(contract: Contract, pair: dict) -> None:
    same = contract.fingerprint(vector_report(VECTORS[pair["a"]])) == contract.fingerprint(
        vector_report(VECTORS[pair["b"]]))
    assert same is (pair["expect"] == "match")


@pytest.mark.parametrize("vector", TRUNCATION["vectors"], ids=lambda vector: vector["name"])
def test_truncation_never_changes_the_fingerprint(contract: Contract, vector: dict) -> None:
    base = {"error_type": "ValueError"}
    assert contract.fingerprint({**base, "frames": expand(vector["expected"])}) == contract.fingerprint(
        {**base, "frames": expand(vector["input"])})


# The strict parser's edge cases.

@pytest.mark.parametrize(
    "body",
    [
        b"\xef\xbb\xbf{}",
        '{"a": 1}'.encode("utf-16"),
        b'{"a": 1, "a": 2}',
        b'{"a": NaN}',
        b'{"a": Infinity}',
        b'{"a": -Infinity}',
        b'{"a": 1.0}',
        b'{"a": 1e3}',
        b'{"a": "\\ud800"}',
        b'{"\\udfff": 1}',
        b"[" * 100_000 + b"]" * 100_000,
        b'{"a": ' * 100_000 + b"1" + b"}" * 100_000,
        b"",
        b"1" * 5000,
    ],
    ids=["bom", "utf16", "duplicate", "nan", "infinity", "minus-infinity", "decimal", "exponent",
         "lone-surrogate", "lone-surrogate-key", "deep-list", "deep-object", "empty", "huge-integer"],
)
def test_parser_refuses(contract: Contract, body: bytes) -> None:
    with pytest.raises(InvalidJson):
        contract.parse(body)


def nested(levels: int) -> bytes:
    return b'{"a": ' * (levels - 1) + b"{}" + b"}" * (levels - 1)


def test_nesting_at_the_limit_parses_and_one_more_is_refused(contract: Contract) -> None:
    assert contract.parse(nested(contract.max_json_depth))
    with pytest.raises(InvalidJson):
        contract.parse(nested(contract.max_json_depth + 1))


def test_invalid_json_carries_no_detail(contract: Contract) -> None:
    with pytest.raises(InvalidJson) as caught:
        contract.parse(b'{"Jane Testpatient": NaN}')
    assert str(caught.value) == "" and caught.value.__cause__ is None


@pytest.mark.parametrize("timestamp", ["2026-02-30T10:00:00.000Z", "2025-02-29T10:00:00.000Z"])
def test_impossible_dates_are_invalid(contract: Contract, timestamp: str) -> None:
    report = contract.parse((FIXTURES / "good/request.json").read_bytes())
    assert contract.is_valid(report)
    assert not contract.is_valid({**report, "timestamp": timestamp})


def test_a_leap_day_is_valid(contract: Contract) -> None:
    report = contract.parse((FIXTURES / "good/request.json").read_bytes())
    assert contract.is_valid({**report, "timestamp": "2028-02-29T10:00:00.000Z"})


# Values come from the contract files, never from the code.

def test_limits_and_placeholders_come_from_the_protocol_file(tmp_path: Path) -> None:
    copy = tmp_path / "v1"
    shutil.copytree(V1, copy, ignore=shutil.ignore_patterns("fixtures"))
    protocol = json.loads((copy / "protocol.json").read_text())
    protocol["max_json_depth"] = 2
    protocol["max_body_bytes"] = 99
    protocol["scrub"]["placeholders"]["task"] = "OtherTask"
    protocol["fingerprint"]["prefix"] = "v9:"
    (copy / "protocol.json").write_text(json.dumps(protocol))
    changed = contract_module.load(copy)

    assert changed.max_body_bytes == 99
    assert changed.parse(b'{"a": {}}') == {"a": {}}
    with pytest.raises(InvalidJson):
        changed.parse(b'{"a": {"b": {}}}')
    report = contract_module.load(V1).parse((FIXTURES / "fake_phi/receiver/task_ssn.json").read_bytes())
    assert changed.scrub(report)[0]["task"] == "OtherTask"
    assert changed.fingerprint(report).startswith("v9:")
