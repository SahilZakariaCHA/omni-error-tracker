"""Checks the fingerprint, truncation and catcher-input expectations for consistency.

Truncation itself is implemented in step 2.
"""

import hashlib
import json

import pytest
from jsonschema import Draft202012Validator

from contract_files import Json, expand, hash_input, load, scrub_changes


@pytest.fixture(scope="module")
def fingerprints() -> Json:
    return load("fixtures/fingerprint/vectors.json")


@pytest.fixture(scope="module")
def truncations() -> list[Json]:
    return load("fixtures/truncation/vectors.json")["vectors"]


@pytest.fixture(scope="module")
def catcher_inputs() -> list[Json]:
    return load("fixtures/fake_phi/catcher_inputs.json")["inputs"]


def test_digest_matches_the_written_hash_input(fingerprints: Json) -> None:
    for vector in fingerprints["vectors"]:
        digest = hashlib.sha256(vector["hash_input"].encode("ascii")).hexdigest()
        assert vector["fingerprint"] == f"v1:{digest}", vector["name"]


def test_hash_input_is_compact_and_well_formed(fingerprints: Json, protocol: Json) -> None:
    rules = protocol["fingerprint"]
    for vector in fingerprints["vectors"]:
        value = json.loads(vector["hash_input"])
        mode, error_type, pairs = value
        assert json.dumps(value, separators=(",", ":")) == vector["hash_input"]
        assert mode in rules["modes"]
        assert error_type == vector["report"]["error_type"]
        assert len(pairs) <= rules["max_frames"]


def test_hash_input_follows_from_the_frames(fingerprints: Json, protocol: Json) -> None:
    for vector in fingerprints["vectors"]:
        report = vector["report"]
        frames = expand(report["frame_runs"])
        actual = hash_input(report["error_type"], frames, protocol["fingerprint"])
        assert actual == vector["hash_input"], vector["name"]


def test_truncation_keeps_the_hash_input(truncations: list[Json], protocol: Json) -> None:
    rules = protocol["fingerprint"]
    for vector in truncations:
        before, after = expand(vector["input"]), expand(vector["expected"])
        assert hash_input("E", before, rules) == hash_input("E", after, rules), vector["name"]


def test_pairs_match_or_differ_as_stated(fingerprints: Json) -> None:
    by_name = {vector["name"]: vector for vector in fingerprints["vectors"]}
    assert len(by_name) == len(fingerprints["vectors"])
    for pair in fingerprints["pairs"]:
        first, second = by_name[pair["a"]], by_name[pair["b"]]
        assert first["report"] != second["report"], pair["purpose"]
        same = first["fingerprint"] == second["fingerprint"]
        assert same is (pair["expect"] == "match"), pair["purpose"]


def test_vector_reports_are_valid_unless_awaiting_truncation(
    fingerprints: Json, protocol: Json, report_validator: Draft202012Validator,
) -> None:
    for vector in fingerprints["vectors"]:
        frames = expand(vector["report"]["frame_runs"])
        fields = {k: v for k, v in vector["report"].items() if k != "frame_runs"}
        report = {**fields, "frames": frames[: protocol["max_frames"]]}
        assert report_validator.is_valid(report), vector["name"]


def test_truncation_keeps_only_existing_frames(truncations: list[Json], protocol: Json) -> None:
    limit = protocol["max_frames"]
    for vector in truncations:
        before, after = expand(vector["input"]), expand(vector["expected"])
        remaining = iter(before)
        assert len(after) == min(len(before), limit), vector["name"]
        assert all(frame in remaining for frame in after), f"{vector['name']}: order changed"


def test_catcher_expectations_are_valid_and_clean(
    catcher_inputs: list[Json], protocol: Json, report_validator: Draft202012Validator,
) -> None:
    base = load("fixtures/good/request.json")
    for case in catcher_inputs:
        if not case["expect"]["reported"]:
            assert set(case["expect"]) == {"reported"}
            continue
        expect = {k: v for k, v in case["expect"].items() if k not in ("reported", "file")}
        crash_file = case["expect"].get("file", "<redacted>")
        frames = [{**base["frames"][0], "file": crash_file}]
        report = {**base, "frames": frames, **expect}
        assert report_validator.is_valid(report), case["name"]
        assert scrub_changes(report, protocol["scrub"]) == {}, case["name"]


def test_stack_inputs_expect_the_crash_frame_first(catcher_inputs: list[Json]) -> None:
    stacks = [case for case in catcher_inputs if "traceback" in case["simulate"]]
    assert stacks
    for case in stacks:
        raised_last = [(f["function"], f["line"]) for f in case["simulate"]["traceback"]]
        expected = [(f["function"], f["line"]) for f in case["expect"]["frames"]]
        assert expected == raised_last[::-1], case["name"]
        assert {f["in_app"] for f in case["expect"]["frames"]} == {True, False}, case["name"]


def test_forbidden_strings_are_planted_and_never_expected(catcher_inputs: list[Json]) -> None:
    assert catcher_inputs
    for case in catcher_inputs:
        planted = json.dumps(case["simulate"])
        expected = json.dumps(case["expect"])
        assert case["must_not_appear"], case["name"]
        for text in case["must_not_appear"]:
            assert text in planted, f"{case['name']}: {text} is not in the simulated error"
            assert text not in expected, f"{case['name']}: {text} is in the expected report"
