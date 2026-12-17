"""The package ships the contract files unchanged and needs nothing but Python."""

import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

import pytest

CATCHER = Path(__file__).resolve().parents[1]
SHIPPED = CATCHER / "src" / "omni_error_catcher" / "contract"
CONTRACT = CATCHER.parent / "contract" / "v1"
NAMES = ("protocol.json", "report.schema.json")


@pytest.mark.parametrize("name", NAMES)
def test_shipped_copy_matches_the_contract(name: str) -> None:
    assert (SHIPPED / name).read_bytes() == (CONTRACT / name).read_bytes(), (
        f"Copy contract/v1/{name} into the catcher package again"
    )


def test_wheel_has_the_contract_and_no_dependencies(tmp_path: Path) -> None:
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(CATCHER)],
        check=True,
        capture_output=True,
    )
    with zipfile.ZipFile(next(tmp_path.glob("*.whl"))) as wheel:
        for name in NAMES:
            shipped = wheel.read(f"omni_error_catcher/contract/{name}")
            assert shipped == (CONTRACT / name).read_bytes()
        metadata_name = next(n for n in wheel.namelist() if n.endswith("METADATA"))
        metadata = Parser().parsestr(wheel.read(metadata_name).decode("utf-8"))
    assert metadata.get_all("Requires-Dist") is None


def test_building_and_sending_need_only_the_standard_library() -> None:
    modules = ["_contract", "config", "paths", "routes", "report", "transport", "sender"]
    code = (
        "import importlib, sys\n"
        f"[importlib.import_module('omni_error_catcher.' + m) for m in {modules!r}]\n"
        "found = {m.partition('.')[0] for m in sys.modules} - set(sys.stdlib_module_names)\n"
        "print(sorted(m for m in found if m in ('django', 'celery', 'jsonschema', 'requests')))"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert result.stdout.strip() == "[]", result.stderr
