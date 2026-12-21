"""Phase 2: apps and their keys."""

import json
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.db import connection
from django.db.models import F

from errors import keys
from errors.models import ENVIRONMENTS, App, AppKey

from .helpers import an_app, as_role, refusal, refused

pytestmark = pytest.mark.django_db
COUNTERS = ("scrubbed_count", "invalid_report_count", "app_mismatch_count")


def schema() -> dict:
    return json.loads((Path(settings.CONTRACT_V1_DIR) / "report.schema.json").read_text())


def test_duplicate_app_name_is_refused() -> None:
    an_app()
    assert refused(an_app)


@pytest.mark.parametrize(
    "name",
    ["sample-app", "a", "app1", "data-crunch-2", "a" * 64, "a" * 65, "Sample", "-app", "app-",
     "app--x", "app_x", "1app", "app\n", "app x", ""],
)
def test_app_names_follow_the_contract(name: str) -> None:
    rule = schema()["properties"]["app"]
    allowed = re.search(rule["pattern"], name) is not None and len(name) <= rule["maxLength"]
    assert refused(lambda: an_app(name)) is not allowed


def test_environments_are_the_contracts() -> None:
    assert set(ENVIRONMENTS) == set(schema()["properties"]["environment"]["enum"])


def a_key(app: App, **fields) -> AppKey:
    values = {"environment": "production", "key_hash": "a" * 64, "key_prefix": "abcdefgh",
              "created_by": "subject-1", **fields}
    return AppKey.objects.create(app=app, **values)


@pytest.mark.parametrize("environment", ["prod", "Production", "", "test"])
def test_unknown_environment_is_refused(environment: str) -> None:
    assert refused(lambda: a_key(an_app(), environment=environment))


def test_duplicate_key_hash_is_refused() -> None:
    app = an_app()
    a_key(app)
    assert refused(lambda: a_key(app, environment="staging"))


@pytest.mark.parametrize("key_hash", ["A" * 64, "a" * 63, "a" * 65, "g" * 64, "oek_" + "a" * 60])
def test_key_hash_must_be_64_lowercase_hex(key_hash: str) -> None:
    assert refused(lambda: a_key(an_app(), key_hash=key_hash))


def test_revoking_needs_both_when_and_who() -> None:
    app = an_app()
    assert refused(lambda: a_key(app, revoked_at="2026-12-21T00:00:00Z"))
    assert refused(lambda: a_key(app, revoked_by="subject-1"))
    a_key(app, revoked_at="2026-12-21T00:00:00Z", revoked_by="subject-1")


@pytest.mark.parametrize("counter", COUNTERS)
def test_counters_only_go_up(counter: str) -> None:
    app = an_app()
    App.objects.filter(pk=app.pk).update(**{counter: F(counter) + 2})
    assert refused(lambda: App.objects.filter(pk=app.pk).update(**{counter: F(counter) - 1}))
    App.objects.filter(pk=app.pk).update(**{counter: F(counter) + 1})
    app.refresh_from_db()
    assert getattr(app, counter) == 3


@pytest.mark.parametrize("counter", COUNTERS)
def test_counters_start_at_zero_and_cannot_be_negative(counter: str) -> None:
    assert getattr(App.objects.get(pk=an_app().pk), counter) == 0
    assert refused(lambda: App.objects.create(name="other-app", display_name="x", **{counter: -1}))


def test_generated_keys_match_the_format_and_are_unique() -> None:
    made = [keys.generate_key() for _ in range(10_000)]
    assert all(keys.KEY_PATTERN.fullmatch(key) for key in made)
    assert len(set(made)) == len(made)


@pytest.mark.parametrize(
    "text", ["", "oek_short", "OEK_" + "a" * 43, "oek_" + "a" * 42, "oek_" + "a" * 44, "oek_" + "a" * 42 + "="]
)
def test_malformed_keys_are_recognised(text: str) -> None:
    assert keys.KEY_PATTERN.fullmatch(text) is None


def test_key_hash_depends_on_the_secret() -> None:
    key = keys.generate_key()
    assert keys.hash_key(key, "secret-one") == keys.hash_key(key, "secret-one")
    assert keys.hash_key(key, "secret-one") != keys.hash_key(key, "secret-two")
    assert re.fullmatch(r"[0-9a-f]{64}", keys.hash_key(key, "secret-one"))


def test_the_plain_key_is_never_stored() -> None:
    app = an_app()
    stored, plain = keys.create_key(app, "staging", created_by="subject-1")
    assert stored.key_hash == keys.hash_key(plain, settings.KEY_HASH_SECRET)
    assert stored.key_prefix == plain[4:12]
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM app_keys")
        values = [str(value) for row in cursor.fetchall() for value in row]
    assert not any(plain in value or plain[4:] in value for value in values)


@pytest.mark.parametrize("extra", ["JUNK", "\n", " "])
def test_the_key_pattern_is_anchored(extra: str) -> None:
    key = keys.generate_key()
    for text in (key + extra, extra + key, "Bearer " + key):
        assert keys.KEY_PATTERN.match(text) is None
        assert keys.KEY_PATTERN.search(text) is None
        assert not keys.is_well_formed(text)
    assert keys.is_well_formed(key)


def test_a_revoked_key_can_never_be_reactivated() -> None:
    app = an_app()
    key = a_key(app, revoked_at="2026-12-21T00:00:00Z", revoked_by="subject-1")
    assert refused(lambda: AppKey.objects.filter(pk=key.pk).update(revoked_at=None, revoked_by=None))
    assert refused(lambda: AppKey.objects.filter(pk=key.pk).update(revoked_at="2026-12-22T00:00:00Z"))
    assert refused(lambda: AppKey.objects.filter(pk=key.pk).update(revoked_by="subject-2"))


def test_screens_revoke_a_key_once_and_for_all() -> None:
    key = a_key(an_app())
    with as_role("screens") as cursor:
        cursor.execute("UPDATE app_keys SET revoked_at = now(), revoked_by = 'subject-1' WHERE id = %s", [key.pk])
    error = refusal("screens", "UPDATE app_keys SET revoked_at = NULL, revoked_by = NULL WHERE id = %s", [key.pk])
    assert "a revoked key stays revoked" in error


def test_unrevoked_keys_keep_their_other_fields_editable_by_the_owner() -> None:
    key = a_key(an_app())
    AppKey.objects.filter(pk=key.pk).update(key_prefix="zzzzzzzz")
