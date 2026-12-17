"""Raises the errors described in contract/v1/fixtures/fake_phi/catcher_inputs.json.

Functions are compiled under the fixture's fake file names, so tracebacks point at files
that don't exist without any real files being written.
"""

import importlib
import json
from collections.abc import Callable
from typing import Any

from contract_files import Json

DEFAULT_PROJECT_ROOT = "/srv/app"


def exception_class(name: str) -> type[BaseException]:
    module, _, attribute = name.rpartition(".")
    return getattr(importlib.import_module(module or "builtins"), attribute)


def make_exception(spec: Json) -> BaseException:
    cls = exception_class(spec["type"])
    args = tuple(spec.get("args", []))
    try:
        exc = cls(*args)
    except TypeError:
        # Classes such as JSONDecodeError need other arguments. The planted text still
        # has to be in the exception, so it goes in args directly.
        exc = cls.__new__(cls)
        exc.args = args
    for note in spec.get("notes", []):
        if hasattr(exc, "add_note"):
            exc.add_note(note)
        else:
            exc.__notes__ = [*getattr(exc, "__notes__", []), note]
    if "cause" in spec:
        exc.__cause__ = make_exception(spec["cause"])
    return exc


def source_path(simulate: Json) -> str:
    source = simulate["source_file"]
    root = simulate.get("project_root", DEFAULT_PROJECT_ROOT)
    return source if source.startswith("/") else f"{root}/{source}"


def compiled(path: str, function: str, line: int, body: str, **names: Any) -> Callable:
    """A function defined in `path` whose body runs at `line`."""
    padding = "\n" * (line - 2)
    source = f"def {function}(*args):\n{padding}    {body}\n"
    namespace = dict(names)
    exec(compile(source, path, "exec"), namespace)  # noqa: S102 - fixed test source
    return namespace[function]


def raiser(simulate: Json) -> Callable[[], None]:
    """A function that raises the case's exception, with its local variables set."""
    local_values = simulate.get("locals", {})
    assignments = "; ".join(f"{name} = {json.dumps(value)}" for name, value in local_values.items())
    body = f"{assignments}; raise exc" if assignments else "raise exc"
    function = compiled(source_path(simulate), "handle", 3, body, exc=None)
    function.__globals__["exc"] = make_exception(simulate["exception"])
    return function


def stack(simulate: Json) -> Callable[[], None]:
    """Nested calls through each frame of the case's traceback, raising in the last."""
    *callers, crash = simulate["traceback"]
    exc = make_exception(simulate["exception"])
    call = compiled(crash["path"], crash["function"], crash["line"], "raise exc", exc=exc)
    for frame in reversed(callers):
        call = compiled(frame["path"], frame["function"], frame["line"], "inner()", inner=call)
    return call
