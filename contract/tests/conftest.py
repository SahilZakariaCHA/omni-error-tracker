import pytest
from jsonschema import Draft202012Validator

from contract_files import Json, load, validator


@pytest.fixture(scope="session")
def schema() -> Json:
    return load("report.schema.json")


@pytest.fixture(scope="session")
def report_validator() -> Draft202012Validator:
    return validator()


@pytest.fixture(scope="session")
def protocol() -> Json:
    return load("protocol.json")


@pytest.fixture(scope="session")
def manifest() -> Json:
    return load("fixtures/manifest.json")


@pytest.fixture(scope="session")
def http_cases() -> Json:
    return load("fixtures/http_cases.json")
