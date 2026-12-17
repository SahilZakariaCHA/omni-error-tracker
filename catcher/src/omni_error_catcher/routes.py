"""Turns a URL resolver pattern into the contract's route format.

Only the pattern is ever read, never the requested path. Anything that isn't simple
becomes None.
"""

import re
from functools import lru_cache

from ._contract import clean

_CONVERTER = re.compile(r"<(?:[^<>:]*:)?([A-Za-z_][A-Za-z0-9_]*)>")
_GROUP_NAME = re.compile(r"\(\?P<([A-Za-z_][A-Za-z0-9_]*)>")
# An escaped character, a whole character class, or any single character. A "]" in first
# place inside a class is a literal.
_REGEX_TOKEN = re.compile(r"\\.|\[\^?(?:\\.|[^\\])(?:\\.|[^\\\]])*\]|.", re.DOTALL)
_ESCAPED_LITERALS = "./-_~"


@lru_cache(maxsize=1024)
def clean_route(pattern: str | None) -> str | None:
    if pattern is None:
        return None
    body = pattern.removeprefix("^").removeprefix("/")
    body = body.removesuffix(r"\Z").removesuffix("$")
    simplified = _simplify(body)
    return None if simplified is None else clean("route", "/" + simplified)


def _simplify(pattern: str) -> str | None:
    parts: list[str] = []
    position = 0
    while position < len(pattern):
        step = _next_part(pattern, position)
        if step is None:
            return None
        text, position = step
        parts.append(text)
    return "".join(parts)


def _next_part(pattern: str, start: int) -> tuple[str, int] | None:
    """Return (route text, next position), or None if the pattern isn't simple."""
    char = pattern[start]
    if char == "<":
        converter = _CONVERTER.match(pattern, start)
        return (f"<{converter[1]}>", converter.end()) if converter else None
    if char == "(":
        return _group(pattern, start)
    if char == "\\":
        literal = pattern[start + 1 : start + 2]
        return (literal, start + 2) if literal and literal in _ESCAPED_LITERALS else None
    if pattern.startswith("/?", start):
        return "/", start + 2
    # Any other regex syntax is left in, and the format check then refuses the route.
    return char, start + 1


def _group(pattern: str, start: int) -> tuple[str, int] | None:
    named = _GROUP_NAME.match(pattern, start)
    if not named and pattern.startswith("(?", start):
        return None
    end = _group_end(pattern, start)
    if end is None:
        return None
    return f"<{named[1] if named else 'var'}>", end


def _group_end(pattern: str, start: int) -> int | None:
    """Position after the bracket that closes the group opened at start."""
    depth = 0
    for token in _REGEX_TOKEN.finditer(pattern, start):
        if token[0] == "(":
            depth += 1
        elif token[0] == ")":
            depth -= 1
            if depth == 0:
                return token.end()
    return None
