"""Writes http_cases.json: which response each request gets, and what ends up stored.

Run from anywhere: python contract/tools/gen_http_cases.py [target folder]

Key states are labels, never real-looking keys. Any request setting that is not listed
on a request takes its value from "defaults".
"""

from typing import Any

from common import Json, pretty, target_from_args, write

REQUEST = "good/request.json"
OVERSIZED = "oversized/one_byte_over.json"
CUT_OFF = "bad/truncated_json.json"
PHI = "fake_phi/receiver"

KEYS = {
    "valid": {"app": "sample-app", "environment": "production"},
    "valid_staging": {"app": "sample-app", "environment": "staging"},
    "valid_other_app": {"app": "sample-app-two", "environment": "production"},
}
REJECTED_KEY_STATES = ["missing", "malformed", "unknown", "revoked", "over_limit"]
DEFAULTS = {
    "request_headers": {"Content-Type": "application/json"},
    "content_length": "correct",
    "database": "up",
}


def accepted(payload: str, key: str = "valid", **settings: Any) -> Json:
    return {
        "key": key, "payload": payload, **settings, "expect": {"status": 202, "code": None},
    }


def refused(payload: str, status: int, code: str, key: str = "valid", **settings: Any) -> Json:
    return {
        "key": key, "payload": payload, **settings, "expect": {"status": status, "code": code},
    }


def rate_limited(payload: str) -> Json:
    request = refused(payload, 429, "rate_limited", "over_limit")
    return {**request, "expect": {**request["expect"], "headers": ["Retry-After"]}}


def case(name: str, *requests: Json) -> Json:
    return {"name": name, "requests": list(requests)}


def sequence(
    name: str, *requests: Json, events: int, issues: int, scrubbed_count: dict[str, int]
) -> Json:
    """Requests sent in order to an empty database, and what it then holds."""
    stored = {"events": events, "issues": issues, "scrubbed_count": scrubbed_count}
    return {**case(name, *requests), "stored": stored}


def key_cases() -> list[Json]:
    return [
        case(f"{state} key", refused(REQUEST, 401, "unauthorized", state))
        for state in ("missing", "malformed", "unknown", "revoked")
    ] + [
        case(
            "bad key wins over an oversized body",
            refused(OVERSIZED, 401, "unauthorized", "unknown"),
        ),
        case("bad key wins over bad JSON", refused(CUT_OFF, 401, "unauthorized", "missing")),
        case("rate limit", rate_limited(REQUEST)),
        case("rate limit wins over an oversized body", rate_limited(OVERSIZED)),
        case("key for another app", refused(REQUEST, 400, "app_mismatch", "valid_other_app")),
        case(
            "key for another environment", refused(REQUEST, 400, "app_mismatch", "valid_staging")
        ),
    ]


def transport_cases() -> list[Json]:
    def with_headers(**headers: str) -> Json:
        return {name.replace("_", "-"): value for name, value in headers.items()}

    utf8 = with_headers(Content_Type="application/json; charset=utf-8")
    latin1 = with_headers(Content_Type="application/json; charset=latin-1")
    plain = with_headers(Content_Type="text/plain")
    gzip = with_headers(Content_Encoding="gzip")
    return [
        case(f"{state} Content-Length", refused(REQUEST, 400, "bad_request", content_length=state))
        for state in ("missing", "invalid", "chunked")
    ] + [
        case("body at the limit", accepted("oversized/at_limit.json")),
        case("body one byte over the limit", refused(OVERSIZED, 413, "report_too_large")),
        case(
            "size wins over content type",
            refused(OVERSIZED, 413, "report_too_large", request_headers=plain),
        ),
        case("UTF-8 charset is allowed", accepted(REQUEST, request_headers=utf8)),
        case("other charset", refused(REQUEST, 400, "bad_request", request_headers=latin1)),
        case("wrong content type", refused(REQUEST, 400, "bad_request", request_headers=plain)),
        case("compressed body", refused(REQUEST, 400, "bad_request", request_headers=gzip)),
    ]


def body_cases() -> list[Json]:
    return [
        case("valid report", accepted(REQUEST)),
        case("bad JSON", refused(CUT_OFF, 400, "invalid_json")),
        case("schema failure", refused("bad/unknown_field.json", 400, "invalid_report")),
        case(
            "schema failure wins over app mismatch",
            refused("bad/unknown_environment.json", 400, "invalid_report", "valid_other_app"),
        ),
        case(
            "impossible date", refused("bad/time_impossible_date.json", 400, "invalid_report")
        ),
        case(
            "unknown field name is not echoed",
            refused(f"{PHI}/name_as_field_name.json", 400, "invalid_report"),
        ),
        case("database unavailable", refused(REQUEST, 503, "unavailable", database="down")),
        case(
            "missing key needs no database",
            refused(REQUEST, 401, "unauthorized", "missing", database="down"),
        ),
        case(
            "malformed key needs no database",
            refused(REQUEST, 401, "unauthorized", "malformed", database="down"),
        ),
        case(
            "unknown key can't be judged without the database",
            refused(REQUEST, 503, "unavailable", "unknown", database="down"),
        ),
        case(
            "database outage wins over an invalid report",
            refused("bad/unknown_field.json", 503, "unavailable", database="down"),
        ),
    ]


def duplicate_sequences() -> list[Json]:
    no_event_id = "good/no_optional_fields.json"
    return [
        sequence(
            "retry with the same event_id is stored once",
            accepted(REQUEST),
            accepted(REQUEST),
            events=1,
            issues=1,
            scrubbed_count={"sample-app": 0},
        ),
        sequence(
            "retry after a database outage is stored once",
            refused(REQUEST, 503, "unavailable", database="down"),
            accepted(REQUEST),
            events=1,
            issues=1,
            scrubbed_count={"sample-app": 0},
        ),
        sequence(
            "first report wins when a later one differs",
            accepted(REQUEST),
            accepted("good/other_error_same_event_id.json"),
            events=1,
            issues=1,
            scrubbed_count={"sample-app": 0},
        ),
        sequence(
            "same event_id from two environments is stored twice",
            accepted(REQUEST),
            accepted("good/staging_same_event_id.json", "valid_staging"),
            events=2,
            issues=2,
            scrubbed_count={"sample-app": 0},
        ),
        sequence(
            "same event_id from two apps is stored twice",
            accepted(REQUEST),
            accepted("good/other_app_same_event_id.json", "valid_other_app"),
            events=2,
            issues=2,
            scrubbed_count={"sample-app": 0, "sample-app-two": 0},
        ),
        sequence(
            "without event_id every copy is stored",
            accepted(no_event_id),
            accepted(no_event_id),
            events=2,
            issues=1,
            scrubbed_count={"sample-app": 0},
        ),
    ]


def scrub_count_sequences() -> list[Json]:
    scrubbed = f"{PHI}/route_uuid.json"
    return [
        sequence(
            "several scrubbed fields count once",
            accepted(f"{PHI}/several_fields.json"),
            events=1,
            issues=1,
            scrubbed_count={"sample-app": 1},
        ),
        sequence(
            "duplicate of a scrubbed report is not counted again",
            accepted(scrubbed),
            accepted(scrubbed),
            events=1,
            issues=1,
            scrubbed_count={"sample-app": 1},
        ),
        sequence(
            "placeholders already set by the catcher are not counted",
            accepted("good/redacted_by_catcher.json"),
            events=1,
            issues=1,
            scrubbed_count={"sample-app": 0},
        ),
    ]


def main() -> None:
    document = {
        "keys": KEYS,
        "rejected_key_states": REJECTED_KEY_STATES,
        "defaults": DEFAULTS,
        "cases": [
            *key_cases(),
            *transport_cases(),
            *body_cases(),
            *duplicate_sequences(),
            *scrub_count_sequences(),
        ],
    }
    write(target_from_args() / "http_cases.json", pretty(document))


if __name__ == "__main__":
    main()
