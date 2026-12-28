"""Starts, reaches and removes the end-to-end stack (compose.yaml).

Each run makes its own certificate authority, certificates and secrets in a private temp folder.
Every Compose command names this project and file outright, so nothing here can touch the
development database in the root compose.yaml.
"""

import json
import os
import secrets
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import redis
from log_checks import (
    SAMPLE_APP,
    SAMPLE_SERVICES,
    Line,
    Pause,
    count_401s,
    parse,
    problems,
    sample_lines,
    sample_problems,
)
from scan import CONTRACT, FIXTURES

PROJECT = "omni-error-tracker-e2e"
PROJECT_LABEL = f"com.docker.compose.project={PROJECT}"
E2E = Path(__file__).resolve().parent
COMPOSE_FILE = E2E / "compose.yaml"
RUN_DIR_PREFIX = "omni-error-tracker-e2e-"
KEEP_VARIABLE = "E2E_KEEP"
SECRET_NAMES = ("E2E_ADMIN_PASSWORD", "E2E_OWNER_PASSWORD", "E2E_RECEIVER_PASSWORD", "E2E_REDIS_PASSWORD",
                "E2E_DJANGO_SECRET_KEY", "E2E_KEY_HASH_SECRET", "E2E_SAMPLE_SECRET_KEY")
# In order: each needs the one before it.
SETUP_STEPS = ("migrate", "secure-database", "keys")
# The app the tests post as themselves. The sample app has its own key.
DIRECT_APP = "old-catcher"
ENVIRONMENT = "development"
PROTOCOL = json.loads((CONTRACT / "protocol.json").read_text(encoding="utf-8"))
ENDPOINT = "/api/errors/v1/events"
CERTIFICATE_DAYS = "2"
# Runs inside a container. Prints the process ID of the worker (a child of the container's first
# process) behind each open connection to a port on another host: 01 means established.
WORKERS_CONNECTED_TO = """
import os, sys
port = ":%04X" % int(sys.argv[1])
sockets = {"socket:[%s]" % line.split()[9] for line in open("/proc/net/tcp").readlines()[1:]
           if line.split()[2].endswith(port) and line.split()[3] == "01"}
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        if open("/proc/%s/stat" % pid).read().rpartition(")")[2].split()[1] != "1":
            continue
        links = [os.readlink("/proc/%s/fd/%s" % (pid, name)) for name in os.listdir("/proc/%s/fd" % pid)]
    except FileNotFoundError:
        continue
    for link in links:
        if link in sockets:
            print(pid)
"""
# Runs inside a sample app. Prints the process ID and start time of the container's first process and
# each of its children: a process that was replaced has another start time, even if the ID is the same.
PROCESSES = """
import os
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        fields = open("/proc/%s/stat" % pid).read().rpartition(")")[2].split()
    except FileNotFoundError:
        continue
    if pid == "1" or fields[1] == "1":
        print("%s:%s" % (pid, fields[19]))
"""
BUILD_SECONDS = 900
COMMAND_SECONDS = 180
START_SECONDS = 60
REQUEST_SECONDS = 20
# gunicorn's 30-second worker timeout keeps running while the receiver is paused.
PAUSE_LIMIT_SECONDS = 20
# Docker may show a line slightly after the receiver has answered.
LOG_SECONDS = 2
# Longer than any gap between a catcher's attempts: its 5-second timeout and a back-off of at most 5.
QUIET_SECONDS = 11
QUIET_LIMIT_SECONDS = 30
COUNTERS = ("scrubbed_count", "invalid_report_count", "app_mismatch_count")


class StackError(RuntimeError):
    pass


@dataclass(frozen=True)
class Reply:
    status: int
    body: Any


@dataclass(frozen=True)
class Stopped:
    """How Docker saw a container end. 137 is Docker's own kill, once `limit_seconds` have passed."""

    exit_code: int
    at: datetime
    limit_seconds: int | None


@dataclass(frozen=True)
class Container:
    id: str
    service: str
    running: bool
    user: str
    read_only: bool
    published_addresses: tuple[str, ...]
    addresses: tuple[str, ...]

    @property
    def is_root(self) -> bool:
        """Whether it runs as root. Docker's `user` may name a group too, and empty means root."""
        return self.user.partition(":")[0] in ("", "0", "root")


class Environment(dict[str, str]):
    """Shows nothing of itself: pytest prints the arguments of the function that failed, and this
    holds the run's secrets and everything in the shell."""

    def __repr__(self) -> str:
        return "<environment>"


def compose_command(*arguments: str) -> list[str]:
    return ["docker", "compose", "-p", PROJECT, "-f", str(COMPOSE_FILE), *arguments]


def compose_environment(values: Mapping[str, str]) -> Environment:
    """The shell's environment without its COMPOSE_ settings, which could point elsewhere."""
    kept = {name: value for name, value in os.environ.items() if not name.startswith("COMPOSE_")}
    return Environment({**kept, **values})


def good_report() -> dict[str, Any]:
    """The contract's good report with a new event ID, as the direct app in development."""
    report = json.loads((FIXTURES / "good/request.json").read_text(encoding="utf-8"))
    return {**report, "app": DIRECT_APP, "environment": ENVIRONMENT, "event_id": str(uuid.uuid4())}


@dataclass
class Stack:
    run_dir: Path
    secrets: dict[str, str] = field(repr=False)
    keys: dict[str, str] = field(default_factory=dict, repr=False)
    # How many 401s the start-up check and the tests caused on purpose. Any other is a fault.
    expected_401s: int = 0
    # Every pause that has ended, for the log check.
    pauses: list[Pause] = field(default_factory=list)
    # Lines the tests caused on purpose in each sample app's log. Any other unusual line is a fault.
    expected_lines: dict[str, Counter[str]] = field(
        default_factory=lambda: {service: Counter() for service in SAMPLE_SERVICES})

    @classmethod
    def create(cls) -> "Stack":
        run_dir = Path(tempfile.mkdtemp(prefix=RUN_DIR_PREFIX))  # mkdtemp makes it 0700
        return cls(run_dir, {name: secrets.token_urlsafe(32) for name in SECRET_NAMES})

    # Starting and stopping.

    def start(self) -> None:
        # A stack left by E2E_KEEP=1 or a killed run still has its old passwords.
        self.remove_containers()
        self._remove_old_run_dirs()
        self.make_certificates()
        (self.run_dir / "keys").mkdir(mode=0o700)
        self.compose("build", "receiver", "sample-web", seconds=BUILD_SECONDS)
        self._run_once("certificates")
        self.compose("up", "-d", "--wait", "postgres", "redis", "broker", seconds=BUILD_SECONDS)  # may pull
        for step in SETUP_STEPS:
            self._run_once(step)
        self.keys = json.loads((self.run_dir / "keys" / "keys.json").read_text(encoding="utf-8"))
        self.compose("up", "-d", "--no-build", "receiver")
        self._wait_until_ready("receiver", self._receiver_is_ready)
        self.start_samples()

    def start_samples(self, *options: str) -> None:
        # --no-deps: they depend on nothing here, and must never restart the tracker side.
        self.compose("up", "-d", "--no-build", "--no-deps", *options, *SAMPLE_SERVICES)
        self._wait_until_ready("sample-web", self._sample_web_is_ready)
        self._wait_until_ready("sample-worker", self._sample_worker_is_ready)

    def stop_samples(self) -> None:
        """Both at once, with Docker's usual SIGTERM and time limit."""
        self.compose("stop", *SAMPLE_SERVICES)

    def how_it_stopped(self, service: str) -> Stopped:
        [stopped] = [each.id for each in self.containers() if each.service == service and not each.running]
        [detail] = json.loads(_run(["docker", "inspect", stopped], seconds=COMMAND_SECONDS))
        return Stopped(detail["State"]["ExitCode"], datetime.fromisoformat(detail["State"]["FinishedAt"]),
                       detail["Config"].get("StopTimeout"))

    def recreate_samples(self) -> None:
        """New containers with new logs, so no line declared for the old ones is expected any more.
        Only for places.scan_then_recreate_samples, which scans the old logs first."""
        self.start_samples("--force-recreate")
        for expected in self.expected_lines.values():
            expected.clear()

    def finish(self) -> None:
        """Removes everything this run made, unless E2E_KEEP=1 asks to leave it running."""
        if os.environ.get(KEEP_VARIABLE) == "1":
            with suppress(StackError):  # the last scan stops these two; there are none if starting failed
                self.compose("start", *SAMPLE_SERVICES)
            return
        try:
            self.remove_containers()
        finally:
            self.remove_run_dir()

    def remove_containers(self) -> None:
        self.compose("--profile", "setup", "down", "-v", "--remove-orphans")
        left = self.containers()
        if left:
            raise StackError(f"still there after down: {[container.service for container in left]}")

    def remove_run_dir(self) -> None:
        shutil.rmtree(self.run_dir)

    def _remove_old_run_dirs(self) -> None:
        """Folders left with that old stack. One project name means only one run at a time."""
        for folder in self.run_dir.parent.glob(f"{RUN_DIR_PREFIX}*"):
            if folder != self.run_dir and not folder.is_symlink() and folder.stat().st_uid == os.getuid():
                shutil.rmtree(folder)

    def compose(self, *arguments: str, seconds: int = COMMAND_SECONDS, with_errors: bool = False) -> str:
        environment = compose_environment({**self.secrets, "E2E_RUN_DIR": str(self.run_dir),
                                           "E2E_USER": f"{os.getuid()}:{os.getgid()}",
                                           # Empty until the keys step has run.
                                           "E2E_SAMPLE_KEY": self.keys.get(SAMPLE_APP, "")})
        return _run(compose_command(*arguments), seconds=seconds, environment=environment, with_errors=with_errors)

    def _run_once(self, service: str) -> None:
        # Never --rm: these containers' logs are scanned too.
        self.compose("run", "--no-deps", "-T", service)

    def _wait_until_ready(self, service: str, is_ready: Callable[[], None]) -> None:
        """Calls `is_ready` until it gets an answer. A wrong answer raises at once."""
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            try:
                is_ready()
            except OSError:
                if not any(container.service == service and container.running for container in self.containers()):
                    raise StackError(f"{service} stopped:\n{self.log(service)}") from None
                time.sleep(0.2)
            else:
                return
        raise StackError(f"{service} didn't answer in {START_SECONDS} s:\n{self.log(service)}")

    def _receiver_is_ready(self) -> None:
        """One real answer. It sends no key, so the log gains exactly one 401."""
        reply = self.post_expecting_401(good_report(), key=None)
        if reply.status != 401:
            raise StackError(f"the receiver answered {reply.status} to a report without a key")

    def _sample_web_is_ready(self) -> None:
        """A page that works. urllib raises HTTPError, an OSError, for a 500, so that is checked too."""
        host, port = self.address("sample-web", 8000)
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/patients/", timeout=REQUEST_SECONDS):
                pass
        except urllib.error.HTTPError as failed:
            with failed:
                raise StackError(f"sample-web answered {failed.code} to a page that should work") from None

    def _sample_worker_is_ready(self) -> None:
        """The worker's own answer to a ping, which it gives once it is taking tasks."""
        try:
            self.execute("sample-worker", "celery", "-A", "sample_site", "inspect", "ping")
        except StackError as failed:
            raise ConnectionError("no worker answered the ping") from failed

    # Stopping and pausing the receiver.

    @contextmanager
    def receiver_stopped(self) -> Iterator[None]:
        """Stops the receiver for the block, then starts the same container again, whatever the block does."""
        try:
            self.compose("stop", "receiver")
            yield
        finally:
            self.compose("start", "receiver")
            self._wait_until_ready("receiver", self._receiver_is_ready)

    @contextmanager
    def receiver_paused(self) -> Iterator[datetime]:
        """Freezes the receiver for the block, and yields the time from which it was frozen.

        The only way tests may pause it. A timer unpauses it at the limit even if the block is
        stuck, and the test then fails.
        """
        [receiver] = [each.id for each in self.containers() if each.service == "receiver" and each.running]
        limit = PAUSE_LIMIT_SECONDS
        lock, unpaused, expired = threading.Lock(), threading.Event(), threading.Event()
        began: datetime | None = None

        def unpause() -> None:
            with lock:
                if unpaused.is_set():
                    return
                ended = datetime.now(UTC)
                _run(["docker", "unpause", receiver], seconds=COMMAND_SECONDS)
                unpaused.set()
                if began is not None:
                    self.pauses.append(Pause(began, ended))

        def expire() -> None:
            expired.set()
            unpause()

        # Started first, so the time Docker takes to pause counts too.
        timer = threading.Timer(limit, expire)
        timer.daemon = True
        timer.start()
        try:
            try:
                _run(["docker", "pause", receiver], seconds=limit)
            except BaseException:
                # It may be paused all the same. If it isn't, unpausing fails, which is fine.
                with suppress(StackError):
                    unpause()
                raise
            began = datetime.now(UTC)
            try:
                yield began
            finally:
                unpause()
        finally:
            timer.cancel()
        if expired.is_set():
            raise StackError(f"the receiver was paused for longer than {limit} s, so the timer unpaused it")

    # Certificates.

    @property
    def ca(self) -> Path:
        return self.run_dir / "ca.crt"

    def make_certificates(self) -> None:
        """A throwaway authority and one certificate each for Postgres and Redis."""
        config = self.run_dir / "openssl.cnf"
        config.write_text("[req]\ndistinguished_name = name\n[name]\n", encoding="utf-8")
        ca_key = self.run_dir / "ca.key"
        self._certificate("ca", config, "basicConstraints=critical,CA:TRUE", "keyUsage=critical,keyCertSign")
        for service in ("postgres", "redis"):
            self._certificate(service, config, "basicConstraints=critical,CA:FALSE",
                              # The tests connect through a port published on 127.0.0.1.
                              f"subjectAltName=DNS:{service},IP:127.0.0.1", signer=(self.ca, ca_key))
        ca_key.unlink()

    def _certificate(self, name: str, config: Path, *extensions: str, signer: tuple[Path, Path] | None = None) -> None:
        signed_by = ["-CA", str(signer[0]), "-CAkey", str(signer[1])] if signer else []
        _run(["openssl", "req", "-x509", "-config", str(config), "-newkey", "ec", "-pkeyopt",
              "ec_paramgen_curve:P-256", "-nodes", "-days", CERTIFICATE_DAYS, "-subj", f"/CN={PROJECT} {name}",
              "-keyout", str(self.run_dir / f"{name}.key"), "-out", str(self.run_dir / f"{name}.crt"), *signed_by,
              *[part for extension in extensions for part in ("-addext", extension)]], seconds=COMMAND_SECONDS)

    # Reaching what runs.

    def address(self, service: str, port: int) -> tuple[str, int]:
        """Where a service's port is published now. Docker picks a new one when it restarts."""
        host, _, published = self.compose("port", service, str(port)).strip().rpartition(":")
        return host, int(published)

    def post(self, report: Any, *, key: str | None) -> Reply:
        host, port = self.address("receiver", 8000)
        headers = {"Content-Type": PROTOCOL["content_type"], **({PROTOCOL["key_header"]: key} if key else {})}
        request = urllib.request.Request(f"http://{host}:{port}{ENDPOINT}", json.dumps(report).encode(), headers)
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_SECONDS) as answer:
                return Reply(answer.status, json.load(answer))
        except urllib.error.HTTPError as refused:
            with refused:
                return Reply(refused.code, json.load(refused))

    def post_expecting_401(self, report: Any, *, key: str | None) -> Reply:
        """Posts with a key that must be refused. The log check then expects one more 401."""
        reply = self.post(report, key=key)
        self.expected_401s += 1
        return reply

    def admin(self, *, sslmode: str = "verify-full") -> psycopg.Connection:
        """A new connection to the tracker database as its admin."""
        host, port = self.address("postgres", 5432)
        return psycopg.connect(host=host, port=port, dbname="tracker", user="postgres",
                               password=self.secrets["E2E_ADMIN_PASSWORD"], sslmode=sslmode,
                               sslrootcert=str(self.ca), connect_timeout=10)

    def redis(self, **options: Any) -> redis.Redis:
        host, port = self.address("redis", 6379)
        return redis.Redis(**{"host": host, "port": port, "password": self.secrets["E2E_REDIS_PASSWORD"],
                              "ssl": True, "ssl_ca_certs": str(self.ca), "ssl_cert_reqs": ssl.CERT_REQUIRED,
                              "ssl_check_hostname": True, "socket_timeout": 5, "decode_responses": True, **options})

    def receiver_workers_on_redis(self) -> set[int]:
        """The receiver's worker processes that hold a connection to Redis, however many each holds."""
        return self.workers_connected_to("receiver", 6379)

    def workers_connected_to(self, service: str, port: int) -> set[int]:
        """A service's worker processes that hold a connection to this port on another host."""
        answer = self.execute(service, "python", "-c", WORKERS_CONNECTED_TO, str(port)).split()
        if not all(pid.isdigit() for pid in answer):
            raise StackError(f"couldn't read which of {service}'s workers are connected to port {port}")
        return {int(pid) for pid in answer}

    def processes(self, service: str) -> set[str]:
        """A sample app's own processes. The same set later means that none was restarted."""
        found = set(self.execute(service, "python", "-c", PROCESSES).split())
        if len(found) < 2:
            raise StackError(f"couldn't read {service}'s processes")
        return found

    def execute(self, service: str, *command: str) -> str:
        """Runs a command inside a running container. Its output isn't part of that container's log."""
        return self.compose("exec", "-T", service, *command, with_errors=True)

    def log(self, service: str, *options: str) -> str:
        return self.compose("logs", "--no-color", "--no-log-prefix", *options, service)

    def expect_line(self, service: str, line: str) -> None:
        """Declares one whole line a test causes in a sample app's log, without gunicorn's time and pid."""
        self.expected_lines[service][line] += 1

    def log_problems(self) -> list[str]:
        """What the logs of the receiver and sample apps, and sample-app's counters, show to be
        wrong (log_checks.py). Lines the tests declared may take a moment to show."""
        deadline = time.monotonic() + LOG_SECONDS
        lines, sample_logs = self._checked_logs()
        while not self._declared_have_come(lines, sample_logs) and time.monotonic() < deadline:
            time.sleep(0.1)
            lines, sample_logs = self._checked_logs()
        found = problems(lines, self.counters(SAMPLE_APP), expected_401s=self.expected_401s, pauses=self.pauses)
        for service, log in sample_logs.items():
            found += sample_problems(service, log, self.expected_lines[service])
        return found

    def _checked_logs(self) -> tuple[list[Line], dict[str, str]]:
        return (parse(self.log("receiver", "--timestamps")),
                {service: self.log(service) for service in SAMPLE_SERVICES})

    def _declared_have_come(self, lines: list[Line], sample_logs: Mapping[str, str]) -> bool:
        return count_401s(lines) >= self.expected_401s and all(
            self.expected_lines[service] <= Counter(sample_lines(log)) for service, log in sample_logs.items())

    def counters(self, app: str) -> dict[str, int]:
        with self.admin() as admin:
            row = admin.execute(f"SELECT {', '.join(COUNTERS)} FROM apps WHERE name = %s", [app]).fetchone()
        if row is None:
            raise StackError(f"{app} has no row in apps")
        return dict(zip(COUNTERS, row, strict=True))

    def wait_until_quiet(self) -> None:
        """Returns once the receiver has logged nothing new for QUIET_SECONDS."""
        started = quiet_since = time.monotonic()
        seen = self.log("receiver")
        while time.monotonic() - quiet_since < QUIET_SECONDS:
            if time.monotonic() - started > QUIET_LIMIT_SECONDS:
                raise StackError(f"the receiver's log didn't go quiet in {QUIET_LIMIT_SECONDS} s")
            time.sleep(0.1)
            if (latest := self.log("receiver")) != seen:
                seen, quiet_since = latest, time.monotonic()

    def container_logs(self) -> dict[str, str]:
        """Each container's whole log by service, one-off and exited ones included (Compose's own
        `logs` leaves one-off containers out). Fails if a setup step's container is missing."""
        logs: dict[str, str] = {}
        for (service, _), log in self.logs_by_container().items():
            logs[service] = logs.get(service, "") + log
        missing = set(SETUP_STEPS) - logs.keys()
        if missing:
            raise StackError(f"no container, so no log, for {sorted(missing)}")
        return logs

    def logs_by_container(self) -> dict[tuple[str, str], str]:
        """Every container's whole log, by service and container ID."""
        return {(container.service, container.id): _run(["docker", "logs", container.id], seconds=COMMAND_SECONDS,
                                                        with_errors=True)
                for container in self.containers()}

    def container_ids_by_name(self) -> set[str]:
        """The project's containers found by name instead of by label, as a check on `containers`."""
        listed = _run(["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}"], seconds=COMMAND_SECONDS)
        return {line.split()[0] for line in listed.splitlines() if line.split()[1].startswith(f"{PROJECT}-")}

    def services(self) -> set[str]:
        """Every service in compose.yaml, the setup steps included."""
        return set(self.compose("--profile", "setup", "config", "--services").split())

    def containers(self) -> list[Container]:
        """Every container of the project, one-off and exited ones included."""
        ids = _run(["docker", "ps", "-aq", "--filter", f"label={PROJECT_LABEL}"], seconds=COMMAND_SECONDS).split()
        details = json.loads(_run(["docker", "inspect", *ids], seconds=COMMAND_SECONDS)) if ids else []
        return [_container(detail) for detail in details]


def _container(detail: dict[str, Any]) -> Container:
    ports = detail["HostConfig"]["PortBindings"] or {}
    return Container(id=detail["Id"], service=detail["Config"]["Labels"]["com.docker.compose.service"],
                     running=detail["State"]["Running"], user=detail["Config"]["User"],
                     read_only=detail["HostConfig"]["ReadonlyRootfs"],
                     published_addresses=tuple(binding["HostIp"] for bindings in ports.values()
                                               for binding in bindings),
                     addresses=tuple(network["IPAddress"] for network in detail["NetworkSettings"]["Networks"].values()
                                     if network["IPAddress"]))


def _run(command: list[str], *, seconds: int, environment: Mapping[str, str] | None = None,
         with_errors: bool = False) -> str:
    """Runs a command and returns its output, with what it wrote to stderr if asked for.

    A failure shows what it printed, never its environment.
    """
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=seconds, env=environment, check=False)
    except FileNotFoundError:
        raise StackError(f"{command[0]} isn't installed; the end-to-end run needs it") from None
    if done.returncode != 0:
        raise StackError(f"{' '.join(command[:8])} failed ({done.returncode}):\n{done.stdout}{done.stderr}")
    return done.stdout + done.stderr if with_errors else done.stdout
