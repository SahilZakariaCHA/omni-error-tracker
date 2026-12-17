import pytest
from jsonschema import Draft202012Validator

from contract_files import Json, load

REQUIRED = {"app", "environment", "error_type", "route", "timestamp", "frames"}
OPTIONAL = {"event_id", "task"}
FRAME_FIELDS = {"file", "function", "line", "in_app"}


@pytest.fixture
def report() -> Json:
    return load("fixtures/good/request.json")


def without(mapping: Json, name: str) -> Json:
    return {key: value for key, value in mapping.items() if key != name}


def test_schema_is_valid_draft_2020_12(schema: Json) -> None:
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(schema)


def test_property_names_equal_the_allowlist(schema: Json) -> None:
    frame = schema["$defs"]["frame"]
    assert set(schema["properties"]) == REQUIRED | OPTIONAL
    assert set(schema["required"]) == REQUIRED
    assert set(frame["properties"]) == set(frame["required"]) == FRAME_FIELDS


def test_every_object_level_is_closed(schema: Json) -> None:
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["frame"]["additionalProperties"] is False


def test_every_string_is_bounded(schema: Json) -> None:
    fields = {**schema["properties"], **schema["$defs"]["frame"]["properties"]}
    strings = {name: rule for name, rule in fields.items() if "string" in rule.get("type", [])}
    fixed_length = {"event_id", "timestamp"}
    assert all("pattern" in rule for rule in strings.values())
    assert {name for name, rule in strings.items() if "maxLength" not in rule} == fixed_length


def test_task_follows_the_same_rules_as_error_type(schema: Json) -> None:
    task, error_type = schema["properties"]["task"], schema["properties"]["error_type"]
    assert (task["pattern"], task["maxLength"]) == (error_type["pattern"], error_type["maxLength"])


@pytest.mark.parametrize("name", sorted(REQUIRED))
def test_omitting_a_required_field_fails(
    report_validator: Draft202012Validator, report: Json, name: str,
) -> None:
    assert not report_validator.is_valid(without(report, name))


@pytest.mark.parametrize("name", sorted(OPTIONAL))
def test_omitting_an_optional_field_passes(
    report_validator: Draft202012Validator, report: Json, name: str,
) -> None:
    assert name in report
    assert report_validator.is_valid(without(report, name))


@pytest.mark.parametrize("name", sorted(FRAME_FIELDS))
def test_omitting_a_frame_field_fails(
    report_validator: Draft202012Validator, report: Json, name: str,
) -> None:
    frame = without(report["frames"][0], name)
    assert not report_validator.is_valid({**report, "frames": [frame]})


def test_unknown_fields_fail_at_both_levels(
    report_validator: Draft202012Validator, report: Json,
) -> None:
    frame = {**report["frames"][0], "extra": 1}
    assert not report_validator.is_valid({**report, "extra": 1})
    assert not report_validator.is_valid({**report, "frames": [frame]})
