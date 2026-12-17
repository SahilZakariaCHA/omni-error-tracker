"""Writes the fingerprint and truncation vectors.

Run from anywhere: python contract/tools/gen_vectors.py [target folder]

Every hash input below is written by hand from the README rules, not computed from the
frames, so a wrong rule in later code can't confirm itself. The digest comes from the
openssl command, and the tests check it again with Python's hashlib.

Long stacks are stored as runs: {"repeat": 500, "frames": [...]}.
"""

import subprocess
from typing import Any

from common import BASE_REPORT, Json, frame, pretty, target_from_args, without, write

SERVICE = frame("billing/services.py", "calculate_total", 88)
VIEW = frame("billing/views.py", "invoice_detail", 41)
MIDDLEWARE = frame("billing/middleware.py", "__call__", 19)
ENTRY = frame("billing/wsgi.py", "application", 7)
HANDLER = frame("django/core/handlers/base.py", "_get_response", 197, in_app=False)
EXCEPTION = frame("django/core/handlers/exception.py", "inner", 55, in_app=False)
DECODER = frame("json/decoder.py", "decode", 344, in_app=False)

# Hash inputs, written by hand.
SERVICE_VIEW_MIDDLEWARE = (
    '[["billing/services.py","calculate_total"],'
    '["billing/views.py","invoice_detail"],'
    '["billing/middleware.py","__call__"]]'
)
BASE_INPUT = f'["in_app","ValueError",{SERVICE_VIEW_MIDDLEWARE}]'
OTHER_TYPE_INPUT = f'["in_app","KeyError",{SERVICE_VIEW_MIDDLEWARE}]'
LIBRARY_ONLY_INPUT = f'["all","ValueError",{SERVICE_VIEW_MIDDLEWARE}]'
OTHER_FUNCTION_INPUT = (
    '["in_app","ValueError",[["billing/services.py","apply_discount"],'
    '["billing/views.py","invoice_detail"],["billing/middleware.py","__call__"]]]'
)
OTHER_FILE_INPUT = (
    '["in_app","ValueError",[["billing/totals.py","calculate_total"],'
    '["billing/views.py","invoice_detail"],["billing/middleware.py","__call__"]]]'
)
SWAPPED_INPUT = (
    '["in_app","ValueError",[["billing/views.py","invoice_detail"],'
    '["billing/services.py","calculate_total"],["billing/middleware.py","__call__"]]]'
)
ONE_FRAME_INPUT = '["in_app","ValueError",[["billing/services.py","calculate_total"]]]'
TWO_FRAME_INPUT = (
    '["in_app","ValueError",[["billing/services.py","calculate_total"],'
    '["billing/views.py","invoice_detail"]]]'
)
NO_FRAME_INPUT = '["none","ValueError",[]]'

BASE_FRAMES = [SERVICE, VIEW, MIDDLEWARE, ENTRY, HANDLER]


def run(repeat: int, *frames: Json) -> Json:
    return {"repeat": repeat, "frames": list(frames)}


def library(source: Json) -> Json:
    return {**source, "in_app": False}


def openssl_sha256(text: str) -> str:
    result = subprocess.run(
        ["openssl", "dgst", "-sha256", "-r"],
        input=text.encode("ascii"),
        capture_output=True,
        check=True,
    )
    return result.stdout.decode("ascii").split()[0]


def vector(name: str, hash_input: str, frame_runs: list[Json], **changes: Any) -> Json:
    fields = {**without(BASE_REPORT, "frames"), **changes}
    return {
        "name": name,
        "report": {**fields, "frame_runs": frame_runs},
        "hash_input": hash_input,
        "fingerprint": f"v1:{openssl_sha256(hash_input)}",
    }


def without_fields(source: Json, *names: str) -> Json:
    return {**source, "report": without(source["report"], *names)}


def matching_vectors() -> list[Json]:
    """All of these share the base fingerprint."""
    base = [run(1, *BASE_FRAMES)]
    moved = [{**item, "line": item["line"] + 100} for item in BASE_FRAMES]
    other_entry = frame("billing/asgi.py", "handle", 3)
    return [
        vector("base", BASE_INPUT, base),
        vector("other_lines", BASE_INPUT, [run(1, *moved)]),
        vector(
            "other_route_and_time",
            BASE_INPUT,
            base,
            route="/reports/<id>/",
            timestamp="2026-03-01T00:00:00.000Z",
        ),
        vector("other_environment", BASE_INPUT, base, environment="staging"),
        vector("other_app", BASE_INPUT, base, app="sample-app-two"),
        vector(
            "other_library_frames",
            BASE_INPUT,
            [run(1, DECODER, SERVICE, EXCEPTION, VIEW, MIDDLEWARE, ENTRY)],
        ),
        vector(
            "other_fourth_frame",
            BASE_INPUT,
            [run(1, SERVICE, VIEW, MIDDLEWARE, other_entry, HANDLER)],
        ),
        vector("recursion_5", BASE_INPUT, [run(5, SERVICE), run(1, VIEW, MIDDLEWARE, ENTRY)]),
        vector("recursion_500", BASE_INPUT, [run(500, SERVICE), run(1, VIEW, MIDDLEWARE, ENTRY)]),
        vector(
            "recursion_500_truncated", BASE_INPUT, [run(48, SERVICE), run(1, VIEW, MIDDLEWARE)]
        ),
        vector(
            "other_event_id", BASE_INPUT, base, event_id="a81d4f7c-02be-4c35-9f16-6b5e7d8c9a01"
        ),
        without_fields(vector("no_event_id", BASE_INPUT, base), "event_id"),
        vector("task_set", BASE_INPUT, base, task="billing.tasks.send_invoice"),
        vector("other_task", BASE_INPUT, base, task="reports.tasks.build_summary"),
        without_fields(vector("no_task", BASE_INPUT, base), "task"),
    ]


def differing_vectors() -> list[Json]:
    other_function = {**SERVICE, "function": "apply_discount"}
    other_file = {**SERVICE, "file": "billing/totals.py"}
    as_library = [library(SERVICE), library(VIEW), library(MIDDLEWARE), library(ENTRY)]
    base = [run(1, *BASE_FRAMES)]
    return [
        vector("other_error_type", OTHER_TYPE_INPUT, base, error_type="KeyError"),
        vector(
            "other_crash_function",
            OTHER_FUNCTION_INPUT,
            [run(1, other_function, VIEW, MIDDLEWARE, ENTRY, HANDLER)],
        ),
        vector(
            "other_crash_file",
            OTHER_FILE_INPUT,
            [run(1, other_file, VIEW, MIDDLEWARE, ENTRY, HANDLER)],
        ),
        vector("swapped_top_two", SWAPPED_INPUT, [run(1, VIEW, SERVICE, MIDDLEWARE, ENTRY)]),
        vector("library_only", LIBRARY_ONLY_INPUT, [run(1, *as_library)]),
        vector("one_frame", ONE_FRAME_INPUT, [run(1, SERVICE, HANDLER)]),
        vector("two_frames", TWO_FRAME_INPUT, [run(1, SERVICE, VIEW, HANDLER)]),
        vector("no_frames", NO_FRAME_INPUT, []),
        vector("no_frames_other_route", NO_FRAME_INPUT, [], route="/reports/<id>/"),
    ]


def pair(a: str, b: str, expect: str, purpose: str) -> Json:
    return {"a": a, "b": b, "expect": expect, "purpose": purpose}


def pairs() -> list[Json]:
    return [
        pair("base", "other_lines", "match", "Line numbers shift between releases"),
        pair("base", "other_route_and_time", "match", "Route and time are not hashed"),
        pair("base", "other_environment", "match", "Issues separate environments, not the hash"),
        pair("base", "other_app", "match", "Issues separate apps, not the hash"),
        pair("base", "other_library_frames", "match", "Library frames are ignored"),
        pair("base", "other_fourth_frame", "match", "Only the top 3 in-app frames count"),
        pair("recursion_5", "recursion_500", "match", "Recursion depth is ignored"),
        pair("recursion_500", "recursion_500_truncated", "match", "Truncation changes nothing"),
        pair("base", "other_event_id", "match", "event_id is not hashed"),
        pair("base", "no_event_id", "match", "An absent event_id changes nothing"),
        pair("base", "task_set", "match", "task is not hashed"),
        pair("task_set", "other_task", "match", "The same failure in two tasks is one issue"),
        pair("base", "no_task", "match", "An absent task changes nothing"),
        pair("no_frames", "no_frames_other_route", "match", "No frames: error type only"),
        pair("base", "other_error_type", "differ", "Error type is hashed"),
        pair("base", "other_crash_function", "differ", "Crash function is hashed"),
        pair("base", "other_crash_file", "differ", "Crash file is hashed"),
        pair("base", "swapped_top_two", "differ", "Order matters"),
        pair("base", "library_only", "differ", "The mode is hashed"),
        pair("one_frame", "two_frames", "differ", "Missing frames are not padded"),
        pair("base", "no_frames", "differ", "An empty stack is its own group"),
    ]


def truncation(name: str, before: list[Json], after: list[Json], purpose: str) -> Json:
    return {"name": name, "input": before, "expected": after, "purpose": purpose}


def truncations() -> list[Json]:
    in_app = run(1, SERVICE, VIEW, MIDDLEWARE)
    return [
        truncation(
            "at_limit", [run(50, SERVICE)], [run(50, SERVICE)], "50 frames are left alone"
        ),
        truncation(
            "one_function", [run(500, SERVICE)], [run(50, SERVICE)], "Keep those nearest the crash"
        ),
        truncation(
            "recursion_then_callers",
            [run(500, SERVICE), run(1, VIEW, MIDDLEWARE, ENTRY)],
            [run(48, SERVICE), run(1, VIEW, MIDDLEWARE)],
            "Fingerprint frames past position 50 are kept. The 4th in-app frame is not",
        ),
        truncation(
            "in_app_after_library",
            [run(60, HANDLER), in_app],
            [run(47, HANDLER), in_app],
            "In-app frames beyond position 50 are kept",
        ),
        truncation(
            "in_app_before_library",
            [in_app, run(60, HANDLER)],
            [in_app, run(47, HANDLER)],
            "Nothing special to keep beyond position 50",
        ),
        truncation(
            "one_in_app_between_library",
            [run(60, HANDLER), run(1, SERVICE), run(10, EXCEPTION)],
            [run(49, HANDLER), run(1, SERVICE)],
            "Fewer than 3 in-app frames leaves more room near the crash",
        ),
        truncation(
            "library_only",
            [run(60, HANDLER), run(1, EXCEPTION, DECODER)],
            [run(48, HANDLER), run(1, EXCEPTION, DECODER)],
            "With no in-app frames, the fingerprint uses library frames, so those are kept",
        ),
    ]


def main() -> None:
    target = target_from_args()
    fingerprints = {"vectors": matching_vectors() + differing_vectors(), "pairs": pairs()}
    write(target / "fingerprint" / "vectors.json", pretty(fingerprints))
    write(target / "truncation" / "vectors.json", pretty({"vectors": truncations()}))


if __name__ == "__main__":
    main()
