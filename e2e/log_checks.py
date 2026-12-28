"""What must hold after every end-to-end test: the logs of the receiver and the sample apps, and
`sample-app`'s counters.

The catcher retries a 429 or 5xx quietly and drops a refused report, so without this check a
fault would look like a slow report, or like nothing sent. The receiver writes one fixed line per
request (tracker/receiver/views.py); this reads them with Docker's timestamps.
"""

import re
from collections import Counter, defaultdict, deque
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

SAMPLE_APP = "sample-app"
FAULTS = ("unexpected error", "database unavailable", "counter update failed", "rate limit store unavailable",
          "WORKER TIMEOUT",
          # gunicorn's own: an error whose text it withholds (tracker/gunicorn.conf.py), and a worker
          # that died. SIGTERM is left out: that is how a worker is stopped on purpose.
          "details withheld", "was sent SIGKILL", "was sent SIGSEGV", "was sent SIGABRT", "exited with code")
# The receiver lets each key send 200 at once. Staying below this keeps the tests clear of it.
MOST_REQUESTS_A_MINUTE = 150
MINUTE = timedelta(seconds=60)
NO_KEY = "-"
REPORT_PREFIX = "report "
REPORT = re.compile(r"report status=(?P<status>\d{3}) code=(?P<code>\S+) key_id=(?P<key_id>\S+) app=(?P<app>\S+) ")

# The sample apps' logs, by contrast, are checked against the lines that are normal there, because a
# leak or a crash can look like anything. A crashed Celery child, for one, isn't logged in the app's format.
SAMPLE_SERVICES = ("sample-web", "sample-worker")
GUNICORN_STAMP = re.compile(r"^\[[^\]]*\] \[\d+\] (?=\[[A-Z]+\] )")
NORMAL_SAMPLE_LINE = re.compile(
    # gunicorn starting, and a worker stopped on purpose.
    r"\[INFO\] (?:Starting gunicorn |Listening at: |Using worker: |Booting worker with pid: |Worker exiting \(pid: "
    r"|Handling signal: |Shutting down: |Worker \(pid:\d+\) was sent SIGTERM!)[\w.:/() ]*"
    # The app's own format: level, logger and exception class (sample_app/app/sample_site/logs.py).
    # The catcher's logger, and a task lost with its worker, are never normal.
    r"|(?:INFO|WARNING|ERROR) (?!omni_error_catcher)[\w.]+ (?!WorkerLostError)(?:\w+|-)")


@dataclass(frozen=True)
class Line:
    at: datetime
    text: str


@dataclass(frozen=True)
class Report:
    at: datetime
    status: int
    code: str
    key_id: str
    app: str


@dataclass(frozen=True)
class Pause:
    """When a test had the receiver paused: from just after it froze to just before it ran again."""

    began: datetime
    ended: datetime


def parse(log: str) -> list[Line]:
    """The lines of a log read with `--timestamps`. Refuses an empty log: it proves nothing."""
    lines = [_line(text) for text in log.splitlines() if text]
    if not lines:
        raise ValueError("the receiver's log is empty")
    return lines


def count_401s(lines: Iterable[Line]) -> int:
    return sum(report.status == 401 for report in _reports(lines))


def app_reports(lines: Iterable[Line], app: str) -> list[Report]:
    return [report for report in _reports(lines) if report.app == app]


def problems(lines: Iterable[Line], counters: Mapping[str, int], *, expected_401s: int,
             pauses: Collection[Pause] = ()) -> list[str]:
    """Everything wrong, one sentence each. `counters` are sample-app's; an empty list means all is well.

    Only sample-app's own refusals logged during one of `pauses` are left out.
    """
    lines = list(lines)
    reports = _reports(lines)
    unauthorized = count_401s(lines)
    found = [f"the receiver logged {fault!r}" for line in lines for fault in FAULTS if fault in line.text]
    found += [problem for report in reports if not _excused(report, pauses) and (problem := _refusal(report))]
    if unauthorized != expected_401s:
        found.append(f"{unauthorized} reports got 401, but the tests caused {expected_401s}")
    found += [f"{SAMPLE_APP}'s {name} is {count}, not 0" for name, count in counters.items() if count]
    found += [f"key_id={key_id} sent {most} requests within 60 seconds; the limit here is {MOST_REQUESTS_A_MINUTE}"
              for key_id, most in _busiest_minutes(reports).items() if most > MOST_REQUESTS_A_MINUTE]
    return found


def sample_lines(log: str) -> list[str]:
    """A sample app's log lines, without the time and process ID gunicorn puts first."""
    return [GUNICORN_STAMP.sub("", line) for line in log.splitlines()]


def sample_problems(service: str, log: str, expected: Counter[str]) -> list[str]:
    """Every line that isn't normal in a sample app's log, by number: its text could be a leak.

    `expected` holds whole lines a test caused on purpose. Each excuses one line for each time it
    was declared, and is itself a problem if it isn't there.
    """
    lines = sample_lines(log)
    if not any(lines):
        raise ValueError(f"{service}'s log is empty")
    missing = Counter(expected)
    found = []
    for number, line in enumerate(lines, start=1):
        if missing[line] > 0:
            missing[line] -= 1
        elif line and not NORMAL_SAMPLE_LINE.fullmatch(line):
            found.append(f"{service}'s log has something other than its normal lines on line {number}")
    if left := missing.total():
        found.append(f"{service}'s log lacks {left} line(s) a test declared")
    return found


def _line(text: str) -> Line:
    stamp, _, rest = text.partition(" ")
    try:
        return Line(datetime.fromisoformat(stamp), rest)
    except ValueError:
        raise ValueError("a log line has no timestamp") from None


def _reports(lines: Iterable[Line]) -> list[Report]:
    return [_report(line) for line in lines if line.text.startswith(REPORT_PREFIX)]


def _report(line: Line) -> Report:
    match = REPORT.match(line.text)
    if match is None:
        raise ValueError("a report line isn't in the format this check knows")
    return Report(line.at, int(match["status"]), match["code"], match["key_id"], match["app"])


def _excused(report: Report, pauses: Iterable[Pause]) -> bool:
    return report.app == SAMPLE_APP and any(pause.began <= report.at <= pause.ended for pause in pauses)


def _refusal(report: Report) -> str | None:
    """A 429 or 5xx for anyone, or anything but 202 for the sample app."""
    refused_sample = report.app == SAMPLE_APP and report.status != 202
    if report.status == 429 or report.status >= 500 or refused_sample:
        return f"{report.app} (key_id={report.key_id}) got {report.status} {report.code}"
    return None


def _busiest_minutes(reports: Iterable[Report]) -> dict[str, int]:
    """The most requests each key sent within any 60 seconds, not only within a clock minute."""
    recent: defaultdict[str, deque[datetime]] = defaultdict(deque)
    most: dict[str, int] = {}
    for report in sorted(reports, key=lambda report: report.at):
        if report.key_id == NO_KEY:
            continue
        window = recent[report.key_id]
        window.append(report.at)
        while report.at - window[0] >= MINUTE:
            window.popleft()
        most[report.key_id] = max(most.get(report.key_id, 0), len(window))
    return most
