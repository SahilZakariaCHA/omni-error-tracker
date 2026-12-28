"""Proof that the scan works: it finds values planted in each place it reads (step 5, phase 5b).

Every planted value is its own and none is a fixture's, so finding one can only mean it was found
where it was planted. Each test also shows that the usual values are still nowhere.
"""

import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import psycopg
from places import Everything, findings, read_after_a_report, scan_then_recreate_samples
from psycopg import sql
from sample import (
    ARRIVAL_SECONDS,
    SAMPLE_ROOT,
    last_event_id,
    log_planted,
    planted_source_line,
)
from scan import Finding, Value, fake_phi, find
from stack import DIRECT_APP, SAMPLE_APP, SAMPLE_SERVICES, Stack, good_report

LONG_RUNNING = ("receiver", "postgres", "redis", "broker", "sample-web", "sample-worker")
TEXT_COLUMN, JSON_COLUMN = Value("text column", "000-98-7601"), Value("frames JSON", "000-98-7602")
STRING_KEY, HASH_FIELD = Value("Redis string", "000-98-7603"), Value("Redis hash field", "000-98-7604")
SLOW_COMMAND = Value("Redis slow log", "000-98-7605")
IN_LOG = {service: Value(f"log of {service}", f"000-98-76{number}")
          for number, service in enumerate(LONG_RUNNING, start=10)}
MESSAGE = {service: Value(f"message in {service}", f"000-98-76{number}")
           for number, service in enumerate(SAMPLE_SERVICES, start=20)}
EXCEPTION = {service: Value(f"exception in {service}", f"000-98-76{number}")
             for number, service in enumerate(SAMPLE_SERVICES, start=30)}
FILE_CONTENT = {service: Value(f"file in {service}", f"000-98-76{number}")
                for number, service in enumerate(("receiver", *SAMPLE_SERVICES), start=40)}
FILE_NAME = Value("file name in sample-web", "000-98-7650")
FUNCTION_NAME = Value("function name in a report", "Avery Plantedname")
PLANTED = [TEXT_COLUMN, JSON_COLUMN, STRING_KEY, HASH_FIELD, SLOW_COMMAND, *IN_LOG.values(), *MESSAGE.values(),
           *EXCEPTION.values(), *FILE_CONTENT.values(), FILE_NAME, FUNCTION_NAME]


def found(stack: Stack, everything: Everything, *wanted: Value) -> Counter[tuple[str, str]]:
    """Where the scan finds these planted values, through the same function as the clean scan. A
    usual value found with them counts too, so nothing can hide behind a plant."""
    return Counter((each.place, each.label) for each in findings(stack, everything, planted=wanted))


def at(*expected: tuple[str, Value]) -> Counter[tuple[str, str]]:
    return Counter((place, value.label) for place, value in expected)


def container(everything: Everything, service: str) -> str:
    [name] = [name for name in everything.containers if name.split()[0] == service]
    return f"container {name}"


def redis_place(everything: Everything, key: str) -> str:
    return f"Redis key #{list(everything.redis).index(key) + 1}"


def file_place(everything: Everything, service: str, path: str) -> str:
    [place] = [place for place, text in everything.files.items()
               if place.startswith(f"{service} ") and text.partition("\n")[0] == path]
    return place


def test_no_planted_value_could_be_found_in_place_of_another() -> None:
    assert len({value.label for value in PLANTED}) == len(PLANTED) == 20
    for value in PLANTED:
        assert find(PLANTED, {"text": value.text}) == [Finding("text", value.label)]
        assert find(fake_phi(), {"text": value.text}) == []


@contextmanager
def planted_in_tables(stack: Stack) -> Iterator[psycopg.Connection]:
    """Two values in a transaction that is always rolled back, whatever the block does."""
    admin = stack.admin()
    try:
        admin.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        text = admin.execute("UPDATE apps SET display_name = %s WHERE name = %s", [TEXT_COLUMN.text, SAMPLE_APP])
        frames = admin.execute("""UPDATE events SET frames = jsonb_set(frames, '{0,function}', to_jsonb(%s::text))
                                   WHERE id = (SELECT max(id) FROM events)""", [JSON_COLUMN.text])
        assert (text.rowcount, frames.rowcount) == (1, 1)
        yield admin
    finally:
        admin.rollback()
        admin.close()


def test_a_value_in_a_text_column_and_in_json_is_found_until_rolled_back(stack: Stack) -> None:
    assert stack.post(good_report(), key=stack.keys[DIRECT_APP]).status == 202  # so there is an event
    with planted_in_tables(stack) as admin:
        during = read_after_a_report(stack, admin)

    assert found(stack, during, TEXT_COLUMN, JSON_COLUMN) == at(
        ("table public.apps, column display_name", TEXT_COLUMN), ("table public.events, column frames", JSON_COLUMN))
    assert found(stack, read_after_a_report(stack), TEXT_COLUMN, JSON_COLUMN) == at()


def test_a_value_in_a_redis_string_and_a_hash_field_is_found_until_deleted(stack: Stack) -> None:
    keys = ("planted:string", "planted:hash")
    with stack.redis() as store:
        try:
            store.set(keys[0], STRING_KEY.text)
            store.hset(keys[1], HASH_FIELD.text, "1")
            during = read_after_a_report(stack)
        finally:
            store.delete(*keys)

    assert found(stack, during, STRING_KEY, HASH_FIELD) == at(
        (redis_place(during, keys[0]), STRING_KEY), (redis_place(during, keys[1]), HASH_FIELD))
    assert found(stack, read_after_a_report(stack), STRING_KEY, HASH_FIELD) == at()


def test_a_value_in_redis_slow_log_is_found_until_it_is_reset(stack: Stack) -> None:
    setting = "slowlog-log-slower-than"
    with stack.redis() as store:
        before = store.config_get(setting)[setting]
        try:
            store.config_set(setting, 0)
            store.echo(SLOW_COMMAND.text)
            store.config_set(setting, before)
            during = read_after_a_report(stack)
        finally:
            store.config_set(setting, before)
            store.slowlog_reset()

    assert found(stack, during, SLOW_COMMAND) == at(("Redis slow log", SLOW_COMMAND))
    assert found(stack, read_after_a_report(stack), SLOW_COMMAND) == at()


def test_a_value_in_a_file_or_its_name_is_found_until_removed(stack: Stack) -> None:
    write = "import sys; open(sys.argv[1], 'w').write(sys.argv[2])"
    folders = {"receiver": "/tmp", "sample-web": "/dev/shm", "sample-worker": "/tmp"}
    paths = [(service, f"{folder}/planted") for service, folder in folders.items()]
    named = ("sample-web", f"/tmp/{FILE_NAME.text}")
    try:
        for service, path in paths:
            stack.execute(service, "python", "-c", write, path, FILE_CONTENT[service].text)
        stack.execute(named[0], "python", "-c", write, named[1], "")
        during = read_after_a_report(stack)
    finally:
        for service, path in (*paths, named):
            stack.execute(service, "rm", "-f", path)

    values = [*FILE_CONTENT.values(), FILE_NAME]
    assert found(stack, during, *values) == at(
        *((file_place(during, service, path), FILE_CONTENT[service]) for service, path in paths),
        (file_place(during, *named), FILE_NAME))
    assert found(stack, read_after_a_report(stack), *values) == at()


def write_to_every_log(stack: Stack) -> None:
    """Through each server's own output: the first process's for the apps, which the check after
    each test then sees too, and a log line of their own for Postgres and both Redis servers."""
    for service in ("receiver", *SAMPLE_SERVICES):
        stack.execute(service, "python", "-c", "import sys; open('/proc/1/fd/2', 'w').write(sys.argv[1] + chr(10))",
                      IN_LOG[service].text)
    for service in SAMPLE_SERVICES:
        stack.expect_line(service, IN_LOG[service].text)
    with stack.admin() as admin:
        admin.execute(sql.SQL("DO {}").format(sql.Literal(f"BEGIN RAISE LOG '{IN_LOG['postgres'].text}'; END")))
    script = "return redis.log(redis.LOG_WARNING, ARGV[1])"
    with stack.redis() as store:
        store.eval(script, 0, IN_LOG["redis"].text)
    stack.execute("broker", "redis-cli", "eval", script, "0", IN_LOG["broker"].text)


def test_a_value_in_each_running_containers_log_is_found(stack: Stack) -> None:
    assert {each.service for each in stack.containers() if each.running} == set(LONG_RUNNING)
    write_to_every_log(stack)

    during = read_after_a_report(stack)

    assert found(stack, during, *IN_LOG.values()) == at(
        *((container(during, service), value) for service, value in IN_LOG.items()))


def test_a_name_no_rule_can_scrub_is_found_where_it_is_stored(stack: Stack) -> None:
    """The whole path: the contract's known gap, so the receiver takes it as it is."""
    report = good_report()
    report["frames"][0]["function"] = "handle_" + FUNCTION_NAME.text.lower().replace(" ", "_")

    assert stack.post(report, key=stack.keys[DIRECT_APP]).status == 202

    assert found(stack, read_after_a_report(stack), FUNCTION_NAME) == at(
        ("table public.events, column frames", FUNCTION_NAME))


def traceback_lines(service: str) -> list[str]:
    """Worked out from the sample app's source, not copied from the log."""
    return ["Traceback (most recent call last):",
            f'  File "{SAMPLE_ROOT}/records/plants.py", line {planted_source_line()}, in log_through_catcher',
            "    raise ValueError(exception)", f"ValueError: {EXCEPTION[service].text}"]


def wait_for(is_so: Callable[[], bool]) -> None:
    deadline = time.monotonic() + ARRIVAL_SECONDS
    while not is_so() and time.monotonic() < deadline:
        time.sleep(0.1)


def test_a_value_from_the_catchers_logger_is_found_and_the_containers_are_recreated(stack: Stack) -> None:
    """Its traceback also prints the fake home folder, the only usual value that may show here, and
    only on that one line. The containers are recreated so that no later test sees it."""
    assert found(stack, read_after_a_report(stack)) == at()
    newest, old = last_event_id(stack), {each.id for each in stack.containers()}
    for service in SAMPLE_SERVICES:
        log_planted(stack, service, message=MESSAGE[service].text, exception=EXCEPTION[service].text)
        for line in (f"ERROR omni_error_catcher {MESSAGE[service].text}", *traceback_lines(service)):
            stack.expect_line(service, line)
    wait_for(lambda: all(EXCEPTION[service].text in stack.log(service) for service in SAMPLE_SERVICES))
    skip = {service: Counter(traceback_lines(service)) for service in SAMPLE_SERVICES}

    during = read_after_a_report(stack)

    values = [*MESSAGE.values(), *EXCEPTION.values()]
    planted = at(*((container(during, service), value) for each in (MESSAGE, EXCEPTION)
                   for service, value in each.items()))
    everywhere = found(stack, during, *values)
    assert planted <= everywhere
    usual = everywhere - planted
    assert {place for place, _ in usual} == {container(during, service) for service in SAMPLE_SERVICES}
    # Without the traceback's lines, the messages are all that is left.
    assert found(stack, during.without(skip), *values) == at(
        *((container(during, service), value) for service, value in MESSAGE.items()))
    # A lost line can't be excused: the same folder on one more line is still found.
    again = {name: log + traceback_lines("sample-web")[1] + "\n" if name.startswith("sample-web") else log
             for name, log in during.containers.items()}
    assert {place for place, _ in found(stack, during.having(again).without(skip))} == {container(during, "sample-web")}

    scan_then_recreate_samples(stack, skip)

    new = {each.id for each in stack.containers()}
    assert (len(old - new), len(new - old)) == (2, 2)
    assert not any(stack.expected_lines.values())
    assert stack.log_problems() == []
    assert found(stack, read_after_a_report(stack), *values) == at()
    # The app's events since are the direct app's only: a log line isn't a report.
    with stack.admin() as admin:
        [(sent,)] = admin.execute("""SELECT count(*) FROM events e JOIN apps a ON a.id = e.app_id
                                      WHERE a.name = %s AND e.id > %s""", [SAMPLE_APP, newest]).fetchall()
    assert sent == 0
