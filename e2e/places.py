"""Reads every place the tracker keeps or prints something, for the fake-PHI scan (scan.py).

Each reader proves that it read everything it should: it compares what it read with a second,
separate list, and raises if anything is missing. A scan of too little must never pass as clean.
"""

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

import psycopg
import redis
from psycopg import sql
from scan import Finding, Value, fake_phi, find, secret
from stack import DIRECT_APP, SAMPLE_SERVICES, Stack, StackError, good_report

# Services that finish their work and exit. Two of them print nothing when all is well.
SILENT_SERVICES = frozenset({"certificates", "keys"})
SYSTEM_SCHEMAS = ["pg_catalog", "information_schema", "pg_toast"]
# The only place meant to hold the app keys' hashes.
KEYS_TABLE = "public.app_keys"
# A bucket may expire between listing Redis's keys and reading them, so the read starts again.
REDIS_ATTEMPTS = 5
# The only folders these containers can write to: their images are read-only.
FILE_SERVICES = ("receiver", *SAMPLE_SERVICES)
WRITABLE_FOLDERS = ("/tmp", "/dev/shm")
# Runs inside a container. Prints each file's path and content, and a link's target. Any folder or
# file it can't read is an error, and so is a pipe or socket, whose content it couldn't show.
LIST_FILES = """
import json, os, stat, sys
def refuse(error):
    raise error
found = []
for root in sys.argv[1:]:
    for folder, folders, files in os.walk(root, onerror=refuse):
        for name in folders + files:
            path = os.path.join(folder, name)
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                content = os.readlink(path)
            elif stat.S_ISDIR(mode):
                content = ""
            elif stat.S_ISREG(mode):
                content = open(path, "rb").read().decode("utf-8", "backslashreplace")
            else:
                raise OSError("not a file, folder or link")
            found.append([path, content])
print(json.dumps(found))
"""


@dataclass(frozen=True)
class Everything:
    """What was read, by place. The text is left out of its repr."""

    # Table, then column, then every row's value on a line of its own.
    tables: Mapping[str, Mapping[str, str]] = field(repr=False)
    rows: Mapping[str, int]
    # By service and container ID, since one service can have more than one container.
    containers: Mapping[str, str] = field(repr=False)
    redis: Mapping[str, str] = field(repr=False)
    # The commands in Redis's slow log. Empty when every command was quick.
    slow_log: str = field(repr=False)
    files: Mapping[str, str] = field(repr=False)

    def places(self) -> dict[str, str]:
        """Every place with its text, named so that a finding says where to look."""
        return {**{f"table {table}, column {column}": text for table, columns in self.tables.items()
                   for column, text in columns.items()},
                **{f"container {name}": log for name, log in self.containers.items()},
                **{f"Redis key #{number}": f"{key}\n{value}"
                   for number, (key, value) in enumerate(self.redis.items(), start=1)},
                "Redis slow log": self.slow_log, **self.files}

    def having(self, containers: Mapping[str, str]) -> "Everything":
        """The same, but with these container logs."""
        return replace(self, containers=containers)

    def without(self, skip: Mapping[str, Counter[str]]) -> "Everything":
        """The same, but for lines a test planted in a service's log (`without_lines`)."""
        return self.having({name: without_lines(log, skip[name.split()[0]]) if name.split()[0] in skip else log
                            for name, log in self.containers.items()})


def without_lines(log: str, skip: Counter[str]) -> str:
    """The log without these whole lines, each skipped only as often as it was planted. The same
    text on any other line stays, so what a skipped line holds is never exempt."""
    left, kept = Counter(skip), []
    for line in log.splitlines():
        if left[line] > 0:
            left[line] -= 1
        else:
            kept.append(line)
    if left.total():
        raise StackError(f"{left.total()} line(s) to skip aren't in the log")
    return "\n".join(kept)


def read_after_a_report(stack: Stack, admin: psycopg.Connection | None = None) -> Everything:
    """A Redis bucket expires 11 seconds after its last use, so a report is sent just before."""
    if stack.post(good_report(), key=stack.keys[DIRECT_APP]).status != 202:
        raise StackError("the report sent before the scan was refused")
    return read_everything(stack, admin)


def read_then_stop_samples(stack: Stack) -> Everything:
    """Everything, with what the sample apps log as they stop. A log is lost with its container, so
    this comes before removing them. Files are read first: a stopped container has none."""
    everything = read_after_a_report(stack)
    stack.stop_samples()
    return everything.having(read_containers(stack))


def scan_then_recreate_samples(stack: Stack, skip: Mapping[str, Counter[str]]) -> None:
    """Recreating a container deletes its log, so everything is scanned for the usual values once
    more just before. `skip` holds the exact traceback lines a test planted, by service."""
    if left := findings(stack, read_then_stop_samples(stack).without(skip)):
        raise StackError("found before recreating the sample apps: "
                         + ", ".join(f"{each.place}: {each.label}" for each in left))
    stack.recreate_samples()


def read_everything(stack: Stack, admin: psycopg.Connection | None = None) -> Everything:
    """Redis first: its buckets expire 11 seconds after the report sent just before this. `admin`
    is a test's own connection, whose open transaction is then read too."""
    store = read_redis(stack)
    tables, rows = read_tables(stack, admin)
    return Everything(tables=tables, rows=rows, containers=read_containers(stack), redis=store,
                      slow_log=read_slow_log(stack), files=read_files(stack))


def key_hashes(everything: Everything) -> list[Value]:
    hashes = everything.tables[KEYS_TABLE]["key_hash"].split()
    return [secret(f"key hash #{number}", text) for number, text in enumerate(hashes, start=1)]


def findings(stack: Stack, everything: Everything, planted: Iterable[Value] = ()) -> list[Finding]:
    """Every fake-PHI value, app key and secret of the run, in every place. The keys' hashes too,
    in every place but the table that is meant to hold them. `planted` values are looked for as well."""
    columns = {name for table in everything.tables.values() for name in table}
    values = [*fake_phi(may_be_stored=columns), *(secret(f"{app} key", key) for app, key in stack.keys.items()),
              *(secret(name, text) for name, text in stack.secrets.items()), *planted]
    places = everything.places()
    without_keys_table = {place: text for place, text in places.items() if not place.startswith(f"table {KEYS_TABLE},")}
    return find(values, places) + find(key_hashes(everything), without_keys_table)


def read_tables(stack: Stack, admin: psycopg.Connection | None = None
                ) -> tuple[dict[str, dict[str, str]], dict[str, int]]:
    """Every table outside Postgres's own schemas, as the admin, whom row security can't limit."""
    if admin is not None:
        return _read_tables(admin)
    with stack.admin() as own:
        # One snapshot, so the rows counted are the rows read.
        own.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        return _read_tables(own)


def _read_tables(admin: psycopg.Connection) -> tuple[dict[str, dict[str, str]], dict[str, int]]:
    columns = _columns(admin)
    tables, rows = {}, {}
    for (schema, table), names in columns.items():
        chosen = sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(name)) for name in names)
        read = admin.execute(sql.SQL("SELECT {} FROM {}").format(chosen, sql.Identifier(schema, table))).fetchall()
        tables[f"{schema}.{table}"] = {name: "\n".join(row[place] or "" for row in read)
                                       for place, name in enumerate(names)}
        rows[f"{schema}.{table}"] = len(read)
    _require_all_tables(admin, rows)
    listed = admin.execute("""SELECT table_schema, table_name, column_name FROM information_schema.columns
                               JOIN information_schema.tables USING (table_schema, table_name)
                               WHERE table_type <> 'VIEW' AND table_schema <> ALL(%s)""", [SYSTEM_SCHEMAS]).fetchall()
    require_all_columns({(*table, name) for table, names in columns.items() for name in names}, set(listed))
    return tables, rows


def _columns(admin: psycopg.Connection) -> dict[tuple[str, str], list[str]]:
    listed = admin.execute("""SELECT n.nspname, c.relname, array_agg(a.attname::text ORDER BY a.attnum)
                                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                                JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                               WHERE c.relkind IN ('r', 'p', 'm', 'f') AND n.nspname <> ALL(%s)
                               GROUP BY n.nspname, c.relname""", [SYSTEM_SCHEMAS]).fetchall()
    return {(schema, table): names for schema, table, names in listed}


def _require_all_tables(admin: psycopg.Connection, rows: Mapping[str, int]) -> None:
    """Against another view of the catalogue, with every row counted again."""
    listed = admin.execute("""SELECT table_schema, table_name FROM information_schema.tables
                               WHERE table_type <> 'VIEW' AND table_schema <> ALL(%s)""", [SYSTEM_SCHEMAS]).fetchall()
    counted = {f"{schema}.{table}": admin.execute(
        sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))).fetchone()[0]
        for schema, table in listed}
    if not counted:
        raise StackError("the database has no tables to scan")
    if rows != counted:
        wrong = sorted(table for table in {*rows, *counted} if rows.get(table) != counted.get(table))
        raise StackError(f"tables not read in full: {wrong}")


def require_all_columns(read: set[tuple[str, str, str]], listed: set[tuple[str, str, str]]) -> None:
    """Each is a schema, table and column. Counting rows doesn't show a column that was left out."""
    if wrong := sorted(".".join(column) for column in read ^ listed):
        raise StackError(f"columns not read, or read but not listed: {wrong}")


def read_containers(stack: Stack) -> dict[str, str]:
    """Every container's whole log, one-off and exited ones included."""
    logs = stack.logs_by_container()
    require_all_containers(logs, ids=stack.container_ids_by_name(), services=stack.services())
    return {f"{service} {container[:12]}": log for (service, container), log in logs.items()}


def require_all_containers(logs: Mapping[tuple[str, str], str], *, ids: set[str], services: set[str]) -> None:
    """Against the containers that have the project's name, and the services in compose.yaml."""
    unread = ids ^ {container for _, container in logs}
    if unread:
        raise StackError(f"containers not read, or read but not listed: {sorted(each[:12] for each in unread)}")
    if missing := services ^ {service for service, _ in logs}:
        raise StackError(f"services without a container that was read: {sorted(missing)}")
    if silent := sorted(service for (service, _), log in logs.items()
                        if service not in SILENT_SERVICES and not log.strip()):
        raise StackError(f"containers with an empty log: {silent}")


def read_files(stack: Stack, services: Sequence[str] = FILE_SERVICES) -> dict[str, str]:
    """Everything in the folders the receiver and sample apps can write to. Numbered, because a
    file's name could be a leak too: it is in the text."""
    read = {}
    for service in services:
        answer = stack.execute(service, "python", "-c", LIST_FILES, *WRITABLE_FOLDERS)
        try:
            found = json.loads(answer)
        except ValueError:
            raise StackError(f"couldn't read every file in {service}") from None
        read |= {f"{service} file #{number}": f"{path}\n{content}"
                 for number, (path, content) in enumerate(found, start=1)}
    return read


def read_redis(stack: Stack) -> dict[str, str]:
    """Every key in every database of the tracker's Redis, with its value."""
    with stack.redis(decode_responses=False) as store:
        for _ in range(REDIS_ATTEMPTS):
            if (read := _read_store(store)) is not None:
                break
        else:
            raise StackError("the tracker's Redis changed during every attempt to read it")
    if not read:
        raise StackError("the tracker's Redis holds no keys, so scanning it proves nothing")
    return read


def read_slow_log(stack: Stack) -> str:
    """Every command in the tracker's Redis slow log, one on each line. Redis keeps the newest only,
    so a full log has lost some. It also shortens a long argument, to its first 128 characters."""
    with stack.redis(decode_responses=False) as store:
        most = int(store.config_get("slowlog-max-len")["slowlog-max-len"])
        length = store.slowlog_len()
        if length >= most:
            raise StackError("Redis's slow log is full, so older commands are gone")
        entries = store.slowlog_get(most)
    if len(entries) < length:
        raise StackError("Redis's slow log wasn't read in full")
    return "\n".join(_text(entry["command"]) for entry in entries)


def _read_store(store: redis.Redis) -> dict[str, str] | None:
    """None if a key came or went while reading, so what was read may not be everything."""
    if any(name != "db0" for name in store.info("keyspace")):
        raise StackError("the tracker's Redis uses a database besides 0, which the scan doesn't read")
    size, keys = store.dbsize(), sorted(set(store.scan_iter()))
    read = {_text(key): _value(store, key) for key in keys}
    if None in read.values() or not size == len(read) == store.dbsize():
        return None
    return read


def _value(store: redis.Redis, key: bytes) -> str | None:
    """A key's whole value as text, field names and scores included. None if the key has gone."""
    kind = store.type(key).decode()
    if kind == "none":
        return None
    readers = {"string": lambda: [store.get(key)],
               "hash": lambda: [part for pair in store.hgetall(key).items() for part in pair],
               "list": lambda: store.lrange(key, 0, -1),
               "set": lambda: store.smembers(key),
               "zset": lambda: [part for member, score in store.zrange(key, 0, -1, withscores=True)
                                for part in (member, str(score).encode())]}
    if kind not in readers:
        raise StackError(f"the scan can't read a Redis value of type {kind}")
    parts = [part for part in readers[kind]() if part is not None]
    return "\n".join(_text(part) for part in parts) if parts else None


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="backslashreplace")
