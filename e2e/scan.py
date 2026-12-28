"""Looks for fake PHI, and for the run's secrets, in text taken from tables and container logs.

The values come from the contract's fake-PHI fixtures. Matching ignores case and accepts other
separators between a value's parts, URL encoding and JSON escapes. It doesn't undo base64,
compression or any other encoding. A finding names the place and the value's label, never the
value or the text around it.
"""

import calendar
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import unquote

CONTRACT = Path(__file__).resolve().parents[1] / "contract" / "v1"
FIXTURES = CONTRACT / "fixtures"
# Field names in the rejected fixtures that are ordinary words, so finding one means nothing.
# Any other field name counts: it could be a patient's name.
GENERIC_FIELD_NAMES = frozenset({"message", "locals", "headers", "cookies", "session", "user", "email", "phone",
                                 "dob", "ssn", "request_body"})
# One part of a path counts on its own when it is this long and holds a digit, as record
# numbers, UUIDs, dates and SSNs do. Shorter ones would match ordinary counts and ids.
MIN_IDENTIFIER_LENGTH = 8
PHONE_PARTS = [3, 3, 4]
URL_DECODES = 2
# Up to three characters between a value's parts, as in "(202) 555-0147". Never a line break.
SEPARATOR = r"(?:[^\w\n]|_){0,3}"
ISO_DATE = re.compile(r"(?<!\d)(\d{4})[-/](\d\d)[-/](\d\d)(?!\d)")
PARTS = re.compile(r"[^\W_]+")
ESCAPED_SPACE = re.compile(r"\\+[nrt]")
JSON_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")


@dataclass(frozen=True)
class Value:
    """Something that must not appear. Its text is left out of its repr."""

    label: str
    text: str = field(repr=False)
    exact: bool = False
    # An ISO date that is also found in other formats.
    is_date: bool = False
    pattern: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not PARTS.search(self.text):
            raise ValueError(f"{self.label}: nothing to look for")
        if self.is_date:
            pattern = _any_date_format(date.fromisoformat(self.text))
        else:
            pattern = re.compile(re.escape(self.text)) if self.exact else _flexible(self.text)
        object.__setattr__(self, "pattern", pattern)


@dataclass(frozen=True)
class Finding:
    place: str
    label: str


def secret(label: str, text: str) -> Value:
    """A key or password: matched as it is, case included."""
    return Value(label, text, exact=True)


def date_value(label: str, day: date) -> Value:
    """A birth date, found in any common format."""
    return Value(label, day.isoformat(), is_date=True)


def find(values: Iterable[Value], places: Mapping[str, str]) -> list[Finding]:
    """Every (place, value) match. Refuses to scan for nothing or in nothing."""
    wanted = list(values)
    if not wanted:
        raise ValueError("no values to look for")
    if not places:
        raise ValueError("no places to look in")
    findings = []
    for place, text in places.items():
        readings = _readings(text)
        findings += [Finding(place, value.label) for value in wanted
                     if any(value.pattern.search(reading) for reading in readings)]
    return findings


def fake_phi(may_be_stored: Iterable[str] = ()) -> list[Value]:
    """Every fake-PHI string in the fixtures, once each.

    From catcher_inputs.json, each `must_not_appear` string. From each receiver fixture, what
    the scrubber replaces or, if the report is rejected, whatever isn't part of text that may
    legitimately be stored: a stored value, a contract name or one of `may_be_stored` (such as
    column names). Known gaps are left out: the contract can't stop them.
    """
    texts: dict[str, str] = {}
    for label, text in [*_catcher_strings(), *_receiver_strings(may_be_stored)]:
        texts.setdefault(text, label)
    dates = {date(*map(int, match.groups())): label for text, label in reversed(texts.items())
             for match in ISO_DATE.finditer(text)}
    return [*(Value(label, text) for text, label in texts.items()),
            *(date_value(f"{label}, as a date", day) for day, label in dates.items())]


def _flexible(text: str) -> re.Pattern[str]:
    """The value's parts in order, with any separators between them and its own ends kept."""
    parts = list(PARTS.finditer(text))
    start, end = text[:parts[0].start()], text[parts[-1].end():]
    pattern = re.escape(start) + SEPARATOR.join(re.escape(part.group()) for part in parts) + re.escape(end)
    # A longer number that happens to contain this one isn't a match.
    before = r"(?<!\d)" if text[0].isdigit() else ""
    if [len(part.group()) for part in parts if part.group().isdigit()] == PHONE_PARTS and before:
        before += "1?"  # a country code right before a phone number, as in "+12025550147"
    after = r"(?!\d)" if text[-1].isdigit() else ""
    return re.compile(before + pattern + after, re.IGNORECASE)


def _any_date_format(day: date) -> re.Pattern[str]:
    """Year, month or day first, with or without leading zeros, or with the month's name.

    Numbers need the same separator twice, or none and all their zeros, and never a colon, so that a
    time next to some other number isn't taken for a date. A two-digit year counts only after "/"
    or, with a month's name, "/" or "-".
    """
    year, short_year, d, m = str(day.year), f"{day.year % 100:02}", f"0?{day.day}", f"0?{day.month}"
    names = f"(?:{calendar.month_name[day.month]}|{calendar.month_abbr[day.month]})"
    nth, gap = f"{d}(?:st|nd|rd|th)?", r"(?:[^\w\n:]|_){1,3}"
    clock = r"(?:\d\d:\d\d(?::\d\d)?(?:\.\d+)? )?"
    numbers = [f"{year}(?P<a>[-/._]|, ?){m}(?P=a){d}", f"{m}(?P<b>[-/._]){d}(?P=b){year}",
               f"{d}(?P<c>[-/._]){m}(?P=c){year}", f"{m}/{d}/{short_year}", f"{d}/{m}/{short_year}",
               f"{day:%Y%m%d}", f"{day:%m%d%Y}", f"{day:%d%m%Y}"]
    named = [f"{nth}(?:{gap}(?:of )?)?{names}(?:{gap})?{year}", f"{nth}[-/]{names}[-/]{short_year}",
             f"{year}{gap}{names}{gap}{nth}"]
    # A letter may come before a number, as in "dob01/01/1980", but not before a month's name.
    return re.compile(rf"(?:(?<!\d)(?<!\d[-/._])(?:{'|'.join([*numbers, *named])})"
                      rf"|(?<![a-z]){names}{gap}{nth}{gap}{clock}{year})(?!\d)", re.IGNORECASE)


def _readings(text: str) -> list[str]:
    """The text as it is, with JSON escapes undone, and with URL encoding undone once and twice. Then
    each of those with escaped line breaks and tabs as spaces, so they can separate a value's parts."""
    readings = [text, JSON_ESCAPE.sub(lambda match: chr(int(match.group(1), 16)), text).replace("\\/", "/")]
    for _ in range(URL_DECODES):
        readings.append(unquote(readings[-1]))
    readings += [ESCAPED_SPACE.sub(" ", reading) for reading in readings]
    return list(dict.fromkeys(readings))


def _load(relative_path: str) -> Any:
    return json.loads((FIXTURES / relative_path).read_text(encoding="utf-8"))


def _catcher_strings() -> Iterator[tuple[str, str]]:
    for item in _load("fake_phi/catcher_inputs.json")["inputs"]:
        for number, text in enumerate(item["must_not_appear"], start=1):
            yield f"catcher input {item['name']} #{number}", text


def _receiver_strings(may_be_stored: Iterable[str]) -> Iterator[tuple[str, str]]:
    entries = [(entry, _load(entry["file"])) for entry in _load("manifest.json")["payloads"]
               if entry["file"].startswith("fake_phi/receiver/") and not entry["known_gap"]]
    schema = json.loads((CONTRACT / "report.schema.json").read_text(encoding="utf-8"))
    kept = {*_strings(schema), *_strings(_load("good/request.json")), *may_be_stored}
    for entry, report in entries:
        if entry["status"] == 202:
            strings = {_at(report, pointer) for pointer in entry["after_scrub"]}
        else:
            strings = {text for text in _strings(report) - GENERIC_FIELD_NAMES
                       if not any(text in allowed for allowed in kept)}
        strings |= {part for text in strings for part in text.split("/")
                    if len(part) >= MIN_IDENTIFIER_LENGTH and any(char.isdigit() for char in part)}
        # A URL without its outer slashes, if a number in it makes it more than ordinary words.
        strings |= {text.strip("/") for text in strings
                    if len(PARTS.findall(text)) > 1 and any(char.isdigit() for char in text)}
        for number, text in enumerate(sorted(strings), start=1):
            yield f"receiver fixture {Path(entry['file']).name} #{number}", text


def _strings(value: Any) -> set[str]:
    """Every string in a JSON value, field names included."""
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return set(value).union(*(_strings(child) for child in value.values()))
    if isinstance(value, list):
        return set().union(*(_strings(child) for child in value))
    return set()


def _at(report: Any, pointer: str) -> str:
    """The original value at a JSON pointer from the manifest."""
    for part in pointer.strip("/").split("/"):
        report = report[int(part)] if isinstance(report, list) else report[part]
    return report
