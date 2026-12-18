from pathlib import Path

import pytest
from omni_error_catcher.paths import Roots, find_roots, locate

ROOTS = Roots(
    project=("/srv/app",),
    libraries=("/srv/app/.venv/lib/python3.12/site-packages", "/usr/lib/python3.12"),
    virtualenv=("/srv/app/.venv",),
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/srv/app/billing/views.py", ("billing/views.py", True)),
        ("/srv/app/./billing/../billing/views.py", ("billing/views.py", True)),
        ("/srv/app/.venv/lib/python3.12/site-packages/django/x.py", ("django/x.py", False)),
        ("/usr/lib/python3.12/json/decoder.py", ("json/decoder.py", False)),
        ("/srv/app/.venv/bin/celery", (".venv/bin/celery", False)),
        ("/srv/app/old/site-packages/lib.py", ("old/site-packages/lib.py", False)),
        ("/srv/app2/billing/views.py", (None, False)),
        ("/srv/app/../../home/jane/x.py", (None, False)),
        ("/srv/app", (None, False)),
        ("<string>", (None, False)),
        ("<frozen importlib._bootstrap>", (None, False)),
        ("billing/views.py", (None, False)),
        ("", (None, False)),
    ],
)
def test_strips_the_longest_root(path: str, expected: tuple[str | None, bool]) -> None:
    assert locate(path, ROOTS) == expected


def test_finds_this_interpreter_and_symlinked_projects(tmp_path: Path) -> None:
    real = tmp_path / "releases" / "7"
    real.mkdir(parents=True)
    link = tmp_path / "current"
    link.symlink_to(real)
    roots = find_roots(str(link))
    assert locate(f"{link}/billing/views.py", roots) == ("billing/views.py", True)
    assert locate(f"{real}/billing/views.py", roots) == ("billing/views.py", True)
    assert locate(pytest.__file__, roots) == ("pytest/__init__.py", False)
    assert locate(__import__("json").__file__, roots) == ("json/__init__.py", False)


@pytest.mark.parametrize("root", [None, "/", "/home", "/mnt/c/Users", "relative"])
def test_unusable_project_root_gives_no_project(root: str | None) -> None:
    assert find_roots(root).project == ()


def test_package_folders_on_the_import_path_are_library_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layered = tmp_path / "layer" / "site-packages"
    elsewhere = tmp_path / "vendor"
    monkeypatch.syspath_prepend(str(elsewhere))
    monkeypatch.syspath_prepend(str(layered))
    roots = find_roots(None)
    assert locate(f"{layered}/requests/api.py", roots) == ("requests/api.py", False)
    assert locate(f"{elsewhere}/x.py", roots) == (None, False)


@pytest.mark.parametrize(
    ("root", "path"),
    [
        ("/home/jane", "/home/jane/billing/views.py"),
        ("/Users/jane", "/Users/jane/billing/views.py"),
        ("/mnt/c/Users/jane", "/mnt/c/Users/jane/billing/views.py"),
    ],
)
def test_a_user_folder_as_project_root_hides_the_name(root: str, path: str) -> None:
    assert locate(path, find_roots(root)) == ("billing/views.py", True)


@pytest.mark.parametrize("root", ["//home", "/home/jane/..", "/HOME", "/Volumes/Data/Users"])
def test_spellings_of_a_home_holder_are_never_a_root(root: str) -> None:
    roots = find_roots(root)
    assert roots.project == ()
    assert locate("/home/jane/billing/views.py", roots) == (None, False)
