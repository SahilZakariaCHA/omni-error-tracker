"""The contract's receiver fixtures, as an out-of-date catcher would post them: not scrubbed.

They share one event ID and say `production`, so each copy gets an ID of its own, and the name and
environment of the app whose key it is sent with.
"""

import json
import uuid
from typing import Any

from scan import FIXTURES
from stack import DIRECT_APP, ENVIRONMENT

FOLDER = "fake_phi/receiver/"
# Two fixtures hold their fake PHI in a field the others have replaced.
KEPT_FIELDS = {"event_id_record_number.json": ("event_id",), "app_is_a_name.json": ("app",)}
# Each fixture's manifest entry, by file name. Known gaps are left out: the contract can't stop them.
REPORTS: dict[str, dict[str, Any]] = {
    entry["file"].removeprefix(FOLDER): entry
    for entry in json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))["payloads"]
    if entry["file"].startswith(FOLDER) and not entry["known_gap"]}


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / FOLDER / name).read_text(encoding="utf-8"))


def prepared(name: str) -> dict[str, Any]:
    """A copy of the fixture, ready to post with the direct app's key."""
    original = fixture(name)
    own = {"app": DIRECT_APP, "environment": ENVIRONMENT, "event_id": str(uuid.uuid4())}
    return {**original, **own, **{field: original[field] for field in KEPT_FIELDS.get(name, ())}}
