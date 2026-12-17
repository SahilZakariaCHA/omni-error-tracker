"""Turns absolute source paths into relative ones, without usernames."""

import os
import site
import sys
import sysconfig
from collections.abc import Iterable
from dataclasses import dataclass

from .config import usable_root

_PACKAGE_FOLDERS = frozenset({"site-packages", "dist-packages"})


@dataclass(frozen=True)
class Roots:
    project: tuple[str, ...]
    libraries: tuple[str, ...]
    virtualenv: tuple[str, ...]


def find_roots(project_root: str | None) -> Roots:
    project = _with_real_paths([project_root]) if project_root and usable_root(project_root) else ()
    in_virtualenv = sys.prefix != sys.base_prefix
    return Roots(
        project=tuple(root for root in project if usable_root(root)),
        libraries=_with_real_paths(_library_folders()),
        virtualenv=_with_real_paths([sys.prefix]) if in_virtualenv else (),
    )


def locate(path: str, roots: Roots) -> tuple[str | None, bool]:
    """Return (path relative to its import root, in_app), or (None, False) if none matches."""
    path = os.path.normpath(path)
    matches = [root for root in roots.project + roots.libraries if _is_under(path, root)]
    if not matches:
        return None, False
    root = max(matches, key=len)
    relative = path[len(root) + 1 :].replace(os.sep, "/")
    in_app = (
        root in roots.project
        and not any(_is_under(path, folder) for folder in roots.virtualenv)
        and _PACKAGE_FOLDERS.isdisjoint(relative.split("/"))
    )
    return relative, in_app


def _is_under(path: str, root: str) -> bool:
    return path.startswith(root + os.sep)


def _library_folders() -> list[str | None]:
    names = ("purelib", "platlib", "stdlib", "platstdlib")
    return [
        *(sysconfig.get_path(name) for name in names),
        *site.getsitepackages(),
        site.getusersitepackages(),
        # Package folders added by .pth files or tools that layer environments.
        *(entry for entry in sys.path if os.path.basename(entry) in _PACKAGE_FOLDERS),
    ]


def _with_real_paths(folders: Iterable[str | None]) -> tuple[str, ...]:
    """Code may be loaded through a symlink or through the folder it points to."""
    known = [os.path.normpath(folder) for folder in folders if folder]
    return tuple(dict.fromkeys(known + [os.path.realpath(folder) for folder in known]))
