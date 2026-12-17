"""The committed fixtures and the scripts that rebuild them must not drift apart."""

import subprocess
import sys
from pathlib import Path

from contract_files import FIXTURES

TOOLS = Path(__file__).resolve().parents[1] / "tools"
HAND_WRITTEN = {"fake_phi/catcher_inputs.json"}


def files_in(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_generators_rebuild_the_committed_fixtures(tmp_path: Path) -> None:
    scripts = sorted(TOOLS.glob("gen_*.py"))
    assert scripts
    for script in scripts:
        subprocess.run([sys.executable, str(script), str(tmp_path)], check=True)
    rebuilt, committed = files_in(tmp_path), files_in(FIXTURES)
    assert set(committed) - set(rebuilt) == HAND_WRITTEN
    assert {name for name in rebuilt if rebuilt[name] != committed.get(name)} == set()
