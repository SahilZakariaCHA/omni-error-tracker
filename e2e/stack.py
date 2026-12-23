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
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg
import redis
from scan import CONTRACT, FIXTURES

PROJECT = "omni-error-tracker-e2e"
PROJECT_LABEL = f"com.docker.compose.project={PROJECT}"
E2E = Path(__file__).resolve().parent
COMPOSE_FILE = E2E / "compose.yaml"
RUN_DIR_PREFIX = "omni-error-tracker-e2e-"
KEEP_VARIABLE = "E2E_KEEP"
SECRET_NAMES = ("E2E_ADMIN_PASSWORD", "E2E_OWNER_PASSWORD", "E2E_RECEIVER_PASSWORD", "E2E_REDIS_PASSWORD",
                "E2E_DJANGO_SECRET_KEY", "E2E_KEY_HASH_SECRET")
# In order: each needs the one before it.
SETUP_STEPS = ("migrate", "secure-database", "keys")
# The app the tests post as themselves. The sample app has its own key (phase 3).
DIRECT_APP = "old-catcher"
ENVIRONMENT = "development"
PROTOCOL = json.loads((CONTRACT / "protocol.json").read_text(encoding="utf-8"))
ENDPOINT = "/api/errors/v1/events"
CERTIFICATE_DAYS = "2"
BUILD_SECONDS = 900
COMMAND_SECONDS = 180
RECEIVER_START_SECONDS = 60
REQUEST_SECONDS = 20


class StackError(RuntimeError):
    pass


@dataclass(frozen=True)
class Reply:
    status: int
    body: Any


@dataclass(frozen=True)
class Container:
    service: str
    running: bool
    user: str
    read_only: bool
    published_addresses: tuple[str, ...]


def compose_command(*arguments: str) -> list[str]:
    return ["docker", "compose", "-p", PROJECT, "-f", str(COMPOSE_FILE), *arguments]


def compose_environment(values: Mapping[str, str]) -> dict[str, str]:
    """The shell's environment without its COMPOSE_ settings, which could point elsewhere."""
    kept = {name: value for name, value in os.environ.items() if not name.startswith("COMPOSE_")}
    return {**kept, **values}


def good_report() -> dict[str, Any]:
    """The contract's good report with a new event ID, as the direct app in development."""
    report = json.loads((FIXTURES / "good/request.json").read_text(encoding="utf-8"))
    return {**report, "app": DIRECT_APP, "environment": ENVIRONMENT, "event_id": str(uuid.uuid4())}


@dataclass
class Stack:
    run_dir: Path
    secrets: dict[str, str] = field(repr=False)
    keys: dict[str, str] = field(default_factory=dict, repr=False)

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
        self.compose("build", "receiver", seconds=BUILD_SECONDS)
        self._run_once("certificates")
        self.compose("up", "-d", "--wait", "postgres", "redis", seconds=BUILD_SECONDS)  # may pull
        for step in SETUP_STEPS:
            self._run_once(step)
        self.keys = json.loads((self.run_dir / "keys" / "keys.json").read_text(encoding="utf-8"))
        self.compose("up", "-d", "--no-build", "receiver")
        self._wait_for_receiver()

    def finish(self) -> None:
        """Removes everything this run made, unless E2E_KEEP=1 asks to leave it running."""
        if os.environ.get(KEEP_VARIABLE) == "1":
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
            if folder != self.run_dir and folder.stat().st_uid == os.getuid():
                shutil.rmtree(folder)

    def compose(self, *arguments: str, seconds: int = COMMAND_SECONDS) -> str:
        environment = compose_environment({**self.secrets, "E2E_RUN_DIR": str(self.run_dir),
                                           "E2E_USER": f"{os.getuid()}:{os.getgid()}"})
        return _run(compose_command(*arguments), seconds=seconds, environment=environment)

    def _run_once(self, service: str) -> None:
        # Never --rm: these containers' logs are scanned too.
        self.compose("run", "--no-deps", "-T", service)

    def _wait_for_receiver(self) -> None:
        """Waits for one real answer. It sends no key, so the log gains exactly one 401."""
        deadline = time.monotonic() + RECEIVER_START_SECONDS
        while time.monotonic() < deadline:
            try:
                reply = self.post(good_report(), key=None)
            except OSError:
                if not any(container.service == "receiver" and container.running
                           for container in self.containers()):
                    raise StackError(f"the receiver stopped:\n{self.log('receiver')}") from None
                time.sleep(0.2)
                continue
            if reply.status != 401:
                raise StackError(f"the receiver answered {reply.status} to a report without a key")
            return
        raise StackError(f"the receiver didn't answer in {RECEIVER_START_SECONDS} s:\n{self.log('receiver')}")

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

    def log(self, service: str) -> str:
        return self.compose("logs", "--no-color", "--no-log-prefix", service)

    def containers(self) -> list[Container]:
        """Every container of the project, one-off and exited ones included."""
        ids = _run(["docker", "ps", "-aq", "--filter", f"label={PROJECT_LABEL}"], seconds=COMMAND_SECONDS).split()
        details = json.loads(_run(["docker", "inspect", *ids], seconds=COMMAND_SECONDS)) if ids else []
        return [_container(detail) for detail in details]


def _container(detail: dict[str, Any]) -> Container:
    ports = detail["HostConfig"]["PortBindings"] or {}
    return Container(service=detail["Config"]["Labels"]["com.docker.compose.service"],
                     running=detail["State"]["Running"], user=detail["Config"]["User"],
                     read_only=detail["HostConfig"]["ReadonlyRootfs"],
                     published_addresses=tuple(binding["HostIp"] for bindings in ports.values()
                                               for binding in bindings))


def _run(command: list[str], *, seconds: int, environment: Mapping[str, str] | None = None) -> str:
    """Runs a command and returns its output. A failure shows what it printed, never its environment."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=seconds, env=environment, check=False)
    except FileNotFoundError:
        raise StackError(f"{command[0]} isn't installed; the end-to-end run needs it") from None
    if done.returncode != 0:
        raise StackError(f"{' '.join(command[:8])} failed ({done.returncode}):\n{done.stdout}{done.stderr}")
    return done.stdout
