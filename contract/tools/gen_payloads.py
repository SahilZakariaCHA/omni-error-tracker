"""Writes the sample report payloads and manifest.json.

Run from anywhere: python contract/tools/gen_payloads.py [target folder]
"""

import json
from typing import Any, NamedTuple

from common import BASE_REPORT, Json, frame, pretty, report, target_from_args, without, write

MAX_BODY_BYTES = 32_768
MAX_JSON_DEPTH = 32
DEFAULT_KEY = {"app": "sample-app", "environment": "production"}


class Payload(NamedTuple):
    file: str
    body: Any  # bytes are written as they are, anything else as indented JSON
    purpose: str
    status: int = 202
    code: str | None = None
    schema_valid: bool | None = True  # None: the body is not parseable JSON
    caught_by: str | None = None
    after_scrub: Json = {}  # JSON pointer -> value the receiver stores instead
    known_gap: bool = False
    key: Json | None = None  # only if the report needs a key other than DEFAULT_KEY

    def raw(self) -> bytes:
        return self.body if isinstance(self.body, bytes) else pretty(self.body)

    def manifest_entry(self) -> Json:
        stored = self.status == 202
        entry = {
            "file": self.file,
            "status": self.status,
            "code": self.code,
            "schema_valid": self.schema_valid,
            "caught_by": self.caught_by,
            "after_scrub": self.after_scrub if stored else None,
            "scrubbed": bool(self.after_scrub) if stored else None,
            "known_gap": self.known_gap,
            "purpose": self.purpose,
        }
        return {**entry, "key": self.key} if self.key else entry


def crash_frame(**changes: Any) -> Json:
    """The base report with changes made to its first frame."""
    first, *rest = BASE_REPORT["frames"]
    return report(frames=[{**first, **changes}, *rest])


# --- Good -------------------------------------------------------------------


def good(name: str, body: Any, purpose: str, key: Json | None = None) -> Payload:
    return Payload(f"good/{name}.json", body, purpose, key=key)


GENERATED_FUNCTION_NAMES = (
    "<lambda>", "<module>", "<listcomp>", "<dictcomp>", "<setcomp>", "<genexpr>",
)

LARGEST_REPORT = {
    "app": "a" * 64,
    "environment": "development",
    "error_type": "E" * 200,
    "event_id": BASE_REPORT["event_id"],
    "task": "t" * 200,
    "route": "/" + "r" * 299,
    "timestamp": BASE_REPORT["timestamp"],
    "frames": [frame("f" * 200, "g" * 128, 9_999_999, in_app=False)] * 50,
}


def good_payloads() -> list[Payload]:
    return [
        good("request", BASE_REPORT, "Typical request error with event_id and a null task"),
        good(
            "no_optional_fields",
            without(BASE_REPORT, "event_id", "task"),
            "event_id and task may both be absent",
        ),
        good(
            "celery_task",
            report(
                error_type="billing.exceptions.InvoiceLocked",
                event_id="a81d4f7c-02be-4c35-9f16-6b5e7d8c9a01",
                task="billing.tasks.send_invoice",
                route=None,
                frames=[
                    frame("billing/tasks.py", "send_invoice", 27),
                    frame("celery/app/trace.py", "trace_task", 453, in_app=False),
                ],
            ),
            "Celery error: task is set and route is null",
        ),
        good(
            "unknown_task",
            report(task="UnknownTask", route=None),
            "Placeholder already set by the catcher, so it is not counted as scrubbed",
        ),
        good(
            "redacted_by_catcher",
            crash_frame(file="<redacted>", function="<redacted>"),
            "Placeholders already set by the catcher, so they are not counted as scrubbed",
        ),
        good(
            "regex_route",
            report(route="/reports/<year>/<var>/"),
            "Route built from a regex with a named and an unnamed group",
        ),
        good("root_route", report(route="/"), "Site root"),
        good("no_frames", report(frames=[]), "Empty stack is valid"),
        good(
            "no_in_app_frames",
            report(
                frames=[
                    frame("json/decoder.py", "decode", 344, in_app=False),
                    frame("celery/app/trace.py", "trace_task", 453, in_app=False),
                ]
            ),
            "Library-only stack",
        ),
        good(
            "special_functions",
            report(
                frames=[
                    frame("billing/rules.py", name, line)
                    for line, name in enumerate(GENERATED_FUNCTION_NAMES, start=1)
                ]
            ),
            "Function names Python generates itself",
        ),
        good(
            "locals_class",
            report(error_type="billing.services.build.<locals>.RuleError"),
            "Exception class defined inside a function",
        ),
        good(
            "app_paths_named_home_and_users",
            report(
                frames=[
                    frame("home/views.py", "index", 12),
                    frame("home/management/commands/sync.py", "handle", 30),
                    frame("home/api/views.py", "list_items", 22),
                    frame("users/models.py", "save", 64),
                ]
            ),
            "Ordinary Django paths that resemble home folders: never rejected or scrubbed",
        ),
        good(
            "date_stamped_migration",
            crash_frame(
                file="billing/migrations/0002_auto_20260115_0930.py", function="forwards"
            ),
            "Django's date-stamped migration names must survive scrubbing",
        ),
        good("null_line", crash_frame(line=None), "Line number is unknown"),
        good(
            "javascript_frames",
            report(
                error_type="TypeError",
                frames=[
                    frame("pages/invoices/[id].js", "Object.render", 18),
                    frame("components/Total.jsx", "<anonymous>", 7),
                    frame("node_modules/@scope/ui/index.js", "$mount", 2201, in_app=False),
                ],
            ),
            "Names and paths a JavaScript catcher will send later",
        ),
        good(
            "staging_same_event_id",
            report(environment="staging"),
            "Same event_id as request.json, sent from another environment",
            key={"app": "sample-app", "environment": "staging"},
        ),
        good(
            "other_error_same_event_id",
            report(error_type="KeyError"),
            "Same app, environment and event_id as request.json, but a different error",
        ),
        good(
            "other_app_same_event_id",
            report(app="sample-app-two"),
            "Same event_id as request.json, sent from another app",
            key={"app": "sample-app-two", "environment": "production"},
        ),
        good(
            "largest_valid",
            json.dumps(LARGEST_REPORT, separators=(",", ":")).encode("ascii"),
            "Every field at its maximum, as compact JSON",
            key={"app": LARGEST_REPORT["app"], "environment": "development"},
        ),
    ]


def nested_report(levels: int) -> Json:
    """The base report with an unknown field that makes it exactly this many levels deep."""
    value: list[Any] = []
    for _ in range(levels - 2):  # the report itself and the innermost list are 2 levels
        value = [value]
    return report(extra=value)


# --- Bad --------------------------------------------------------------------


def bad(name: str, body: Any, purpose: str) -> Payload:
    """Parses, but the schema rejects it."""
    return Payload(
        f"bad/{name}.json", body, purpose, 400, "invalid_report", False, "schema"
    )


def unparseable(name: str, body: bytes, purpose: str) -> Payload:
    return Payload(f"bad/{name}.json", body, purpose, 400, "invalid_json", None, "parser")


def edited(old: str, new: bytes) -> bytes:
    """The base report's JSON text with one piece replaced, for samples json can't write."""
    text = pretty(BASE_REPORT)
    if text.count(old.encode("ascii")) != 1:
        raise ValueError(f"expected exactly one {old!r} in the base report")
    return text.replace(old.encode("ascii"), new)


BAD_PATHS = {
    "file_absolute": ("/srv/app/billing/views.py", "Absolute path"),
    "file_windows": ("C:\\app\\billing\\views.py", "Windows path"),
    "file_drive_letter": ("C:/app/billing/views.py", "Drive letter with forward slashes"),
    "file_tilde": ("~/app/billing/views.py", "Home shortcut"),
    "file_parent": ("../billing/views.py", "Parent folder"),
    "file_inner_parent": ("billing/../secrets.py", "Parent folder inside the path"),
    "file_dot_venv": (".venv/lib/django/http.py", "Virtualenv folder was not stripped"),
    "file_site_packages": (
        "venv/lib/python3.12/site-packages/django/http.py",
        "Import root was not stripped",
    ),
    "file_trailing_newline": ("billing/views.py\n", "A bare $ in Python would accept this"),
}


def missing_field_payloads() -> list[Payload]:
    first = BASE_REPORT["frames"][0]
    optional = ("event_id", "task")
    return [
        bad(f"missing_{name}", without(BASE_REPORT, name), f"Required field {name} is missing")
        for name in without(BASE_REPORT, *optional)
    ] + [
        bad(
            f"missing_frame_{name}",
            report(frames=[without(first, name)]),
            f"Required frame field {name} is missing",
        )
        for name in first
    ]


def schema_failure_payloads() -> list[Payload]:
    upper_id = BASE_REPORT["event_id"].upper()
    return [
        bad("not_an_object", [BASE_REPORT], "Top level is a list"),
        bad("wrong_type_error_type", report(error_type=42), "error_type is a number"),
        bad("wrong_type_line", crash_frame(line="88"), "line is a string"),
        bad("wrong_type_in_app", crash_frame(in_app=1), "in_app is a number"),
        bad("wrong_type_frames", report(frames={}), "frames is an object"),
        bad("unknown_environment", report(environment="prod"), "Not an allowed environment"),
        bad("unknown_field", report(release="1.2.3"), "Unknown field at the top level"),
        bad("unknown_frame_field", crash_frame(column=5), "Unknown field inside a frame"),
        bad(
            "scrubbed_sent_by_client",
            report(scrubbed=False),
            "scrubbed is set by the receiver and may not be sent",
        ),
        bad("event_id_null", report(event_id=None), "event_id must be absent, not null"),
        bad(
            "event_id_uppercase",
            report(event_id=upper_id),
            "Must be lowercase so duplicates compare equal",
        ),
        bad(
            "event_id_uuid1",
            report(event_id="3f2b8c1e-5d47-1a9b-8e60-1c7d9f0a2b34"),
            "UUIDv1 reveals a machine address and time",
        ),
        bad("event_id_not_uuid", report(event_id="12345"), "Not a UUID"),
        bad("task_with_spaces", report(task="send invoice"), "task contains a space"),
        bad(
            "task_with_arguments",
            report(task="billing.tasks.send_invoice(42)"),
            "task contains arguments",
        ),
        bad("route_with_converter", report(route="/invoices/<int:id>/"), "Converter not dropped"),
        bad("route_without_slash", report(route="invoices/<id>/"), "No leading slash"),
        bad(
            "time_with_offset",
            report(timestamp="2026-01-15T09:30:00.125+00:00"),
            "Python's isoformat() ending instead of Z",
        ),
        bad(
            "time_without_milliseconds",
            report(timestamp="2026-01-15T09:30:00Z"),
            "Milliseconds are missing",
        ),
        bad(
            "too_many_frames",
            report(frames=[frame("billing/tree.py", "walk", 9)] * 51),
            "51 frames",
        ),
        bad(
            "nesting_at_limit",
            nested_report(MAX_JSON_DEPTH),
            "32 levels is allowed by the parser, so the unknown field is what fails",
        ),
        bad(
            "error_type_trailing_newline",
            report(error_type="ValueError\n"),
            "A bare $ in Python would accept this",
        ),
    ] + [bad(name, crash_frame(file=path), purpose) for name, (path, purpose) in BAD_PATHS.items()]


def date_check_payloads() -> list[Payload]:
    return [
        Payload(
            "bad/time_impossible_date.json",
            report(timestamp="2026-02-30T09:30:00.125Z"),
            "30 February passes the pattern, so the receiver must check the date",
            400,
            "invalid_report",
            True,
            "date_check",
        )
    ]


def unparseable_payloads() -> list[Payload]:
    text = pretty(BASE_REPORT)
    return [
        unparseable(
            "duplicate_key",
            edited('"task": null,', b'"task": null,\n  "task": "billing.tasks.send_invoice",'),
            "Parsers disagree on which duplicate wins",
        ),
        unparseable(
            "nan",
            edited('"line": 88', b'"line": NaN'),
            "Python accepts NaN by default, but it is not JSON",
        ),
        unparseable(
            "line_with_decimal_point",
            edited('"line": 88', b'"line": 88.0'),
            "JSON Schema counts 88.0 as an integer, so the parser must reject it",
        ),
        unparseable(
            "nesting_over_limit",
            pretty(nested_report(MAX_JSON_DEPTH + 1)),
            "33 levels is one too many",
        ),
        unparseable("truncated_json", text[:120], "Body was cut off"),
        unparseable("invalid_utf8", edited('"ValueError"', b'"Value\xffError"'), "Not UTF-8"),
        unparseable("utf8_bom", b"\xef\xbb\xbf" + text, "Byte order mark before the JSON"),
        unparseable("empty", b"", "Empty body"),
        unparseable(
            "deep_nesting",
            b"[" * 10_000 + b"]" * 10_000,
            "Nesting that can exhaust a recursive parser",
        ),
    ]


# --- Oversized --------------------------------------------------------------


def oversized_payloads() -> list[Payload]:
    compact = json.dumps(BASE_REPORT, separators=(",", ":")).encode("ascii")
    return [
        Payload(
            "oversized/at_limit.json",
            compact.ljust(MAX_BODY_BYTES),
            "Exactly the byte limit, padded with spaces",
        ),
        Payload(
            "oversized/one_byte_over.json",
            compact.ljust(MAX_BODY_BYTES + 1),
            "One byte over the limit, otherwise valid",
            413,
            "report_too_large",
            True,
            "size_limit",
        ),
    ]


# --- Fake PHI ---------------------------------------------------------------


def phi_rejected(name: str, body: Json, purpose: str) -> Payload:
    return Payload(
        f"fake_phi/receiver/{name}.json", body, purpose, 400, "invalid_report", False, "schema"
    )


def phi_scrubbed(name: str, body: Json, purpose: str, after_scrub: Json) -> Payload:
    return Payload(
        f"fake_phi/receiver/{name}.json",
        body,
        purpose,
        caught_by="scrubber",
        after_scrub=after_scrub,
    )


def phi_gap(name: str, body: Json, purpose: str, caught_by: str) -> Payload:
    return Payload(
        f"fake_phi/receiver/gap_{name}.json",
        body,
        f"KNOWN GAP, not protection: {purpose}",
        caught_by=caught_by,
        known_gap=True,
    )


RAW_URLS = {
    "numeric_id": ("/patients/12345/", "Numeric ID"),
    "ssn": ("/patients/000-12-3456/", "SSN"),
    "birth_date": ("/patients/1980-01-01/", "Birth date"),
    "query_string": ("/patients/?name=testpatient", "Query string"),
    "email": ("/patients/jane@example.com/", "Email address"),
}

USERNAME_PATHS = {
    "absolute": "/home/jane.testpatient/app/views.py",
    "windows": "C:/Users/jane.testpatient/app/views.py",
    "users_folder": "Users/jane.testpatient/app/views.py",
    "tilde": "~jane/app/views.py",
}


SCRUBBED_PATHS = {
    "ssn_in_folders": ("exports/000/12/3456/load.py", "SSN split across folders"),
    "birth_date_in_folders": ("exports/1980/01/01/load.py", "Birth date split across folders"),
    "phone_with_brackets": ("exports/(202)555-0147.py", "Phone number with brackets"),
    "email": ("exports/jane@example.com/load.py", "Email address as a folder"),
    "wsl_home_folder": ("mnt/c/Users/jane.testpatient/app/views.py", "Windows home under WSL"),
    "usr_home_folder": ("usr/home/jane.testpatient/app/views.py", "Home folder under /usr"),
}


def phi_rejected_payloads() -> list[Payload]:
    return [
        phi_rejected(
            "message",
            report(message="No record for Jane Testpatient, SSN 000-12-3456"),
            "Error text added to a report",
        ),
        phi_rejected(
            "frame_locals",
            crash_frame(locals={"patient_name": "Jane Testpatient", "ssn": "000-12-3456"}),
            "Local variables added to a frame",
        ),
        phi_rejected(
            "request_body",
            report(request_body={"dob": "1980-01-01", "phone": "202-555-0147"}),
            "Request body",
        ),
        phi_rejected(
            "headers", report(headers={"X-Patient-Name": "Jane Testpatient"}), "Request headers"
        ),
        phi_rejected("cookies", report(cookies={"session": "jane.testpatient"}), "Cookies"),
        phi_rejected("user", report(user={"email": "jane@example.com"}), "User details"),
        phi_rejected(
            "name_as_field_name",
            report(**{"Jane Testpatient": True}),
            "A name used as a field name: responses and logs must not repeat it",
        ),
        phi_rejected(
            "error_type_with_message",
            report(error_type="ValueError: Jane Testpatient"),
            "Message joined to the error type",
        ),
        phi_rejected(
            "task_with_name_argument",
            report(task="billing.tasks.send(Jane Testpatient)"),
            "Task arguments joined to the task name",
        ),
        phi_rejected(
            "event_id_record_number",
            report(event_id="mrn00012345"),
            "Record number used as the event ID",
        ),
    ] + [
        phi_rejected(
            f"route_{name}", report(route=url), f"{what} in a real URL instead of a pattern"
        )
        for name, (url, what) in RAW_URLS.items()
    ] + [
        phi_rejected(f"file_username_{name}", crash_frame(file=path), "Username in a file path")
        for name, path in USERNAME_PATHS.items()
    ]


def phi_key_check_payloads() -> list[Payload]:
    return [
        Payload(
            "fake_phi/receiver/app_is_a_name.json",
            report(app="jane-testpatient"),
            "A name looks like a valid app, so only the key check stops it",
            400,
            "app_mismatch",
            True,
            "key_check",
        )
    ]


def phi_scrubbed_payloads() -> list[Payload]:
    return [
        phi_scrubbed(
            "task_ssn",
            report(task="exports.tasks.run_000_12_3456", route=None),
            "SSN in a dynamically built task name",
            {"/task": "UnknownTask"},
        ),
        phi_scrubbed(
            "error_type_ssn",
            report(error_type="billing.Error_000_12_3456"),
            "SSN in a dynamically built class name",
            {"/error_type": "UnknownError"},
        ),
        phi_scrubbed(
            "file_home_folder",
            crash_frame(file="home/jane.testpatient/app/views.py"),
            "Username left after only the leading slash was stripped",
            {"/frames/0/file": "<redacted>"},
        ),
        phi_scrubbed(
            "route_record_number",
            report(route="/patients/mrn00012345/"),
            "Record number containing letters",
            {"/route": None},
        ),
        phi_scrubbed(
            "route_uuid",
            report(route="/patients/7c9e6679-7425-40de-944b-e07fc1f90ae7/"),
            "Patient UUID in a real URL",
            {"/route": None},
        ),
        phi_scrubbed(
            "route_prefixed_birth_date",
            report(route="/patients/dob-1980-01-01/"),
            "Birth date behind a letter prefix",
            {"/route": None},
        ),
        phi_scrubbed(
            "function_ssn",
            crash_frame(function="lookup_000_12_3456"),
            "SSN written with underscores",
            {"/frames/0/function": "<redacted>"},
        ),
        phi_scrubbed(
            "file_phone",
            crash_frame(file="exports/202-555-0147.py"),
            "Phone number in a filename",
            {"/frames/0/file": "<redacted>"},
        ),
        *[
            phi_scrubbed(
                f"file_{name}", crash_frame(file=path), purpose, {"/frames/0/file": "<redacted>"}
            )
            for name, (path, purpose) in SCRUBBED_PATHS.items()
        ],
        phi_scrubbed(
            "several_fields",
            {
                **crash_frame(file="exports/202-555-0147.py", function="lookup_000_12_3456"),
                "route": "/patients/mrn00012345/",
            },
            "Several hits in one report add only 1 to the app's count",
            {
                "/route": None,
                "/frames/0/file": "<redacted>",
                "/frames/0/function": "<redacted>",
            },
        ),
    ]


def phi_gap_payloads() -> list[Payload]:
    identifier = "a name in a code identifier can't be detected reliably. Reviewed in step 9"
    return [
        phi_gap(
            "route_name",
            report(route="/patients/jane-testpatient/"),
            "a name in a real URL. Prevented only because the catcher never reads the URL",
            "catcher_only",
        ),
        phi_gap(
            "function_name", crash_frame(function="handle_jane_testpatient"), identifier, "nothing"
        ),
        phi_gap(
            "error_type_name",
            report(error_type="records.JaneTestpatientError"),
            identifier,
            "nothing",
        ),
        phi_gap(
            "file_name", crash_frame(file="records/jane_testpatient.py"), identifier, "nothing"
        ),
        phi_gap(
            "task_name",
            report(task="records.tasks.sync_jane_testpatient", route=None),
            identifier,
            "nothing",
        ),
    ]


def all_payloads() -> list[Payload]:
    return [
        *good_payloads(),
        *missing_field_payloads(),
        *schema_failure_payloads(),
        *date_check_payloads(),
        *unparseable_payloads(),
        *oversized_payloads(),
        *phi_rejected_payloads(),
        *phi_key_check_payloads(),
        *phi_scrubbed_payloads(),
        *phi_gap_payloads(),
    ]


def main() -> None:
    target = target_from_args()
    payloads = all_payloads()
    for payload in payloads:
        write(target / payload.file, payload.raw())
    manifest = {
        "default_key": DEFAULT_KEY,
        "payloads": [payload.manifest_entry() for payload in payloads],
    }
    write(target / "manifest.json", pretty(manifest))


if __name__ == "__main__":
    main()
