from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "image_gen"
SCANNED = ["backends", "jobs"]
MUTABLE_CALLS = {"dict", "list", "set", "defaultdict", "deque", "OrderedDict", "Counter"}


def module_level_mutables(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    found: list[str] = []
    for node in tree.body:
        value: ast.expr | None = None
        if isinstance(node, ast.Assign | ast.AnnAssign):
            value = node.value
        if value is None:
            continue
        if (
            isinstance(value, ast.Dict | ast.List | ast.Set | ast.ListComp | ast.DictComp)
            or (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id in MUTABLE_CALLS
            )
            or (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Attribute)
                and value.func.attr in MUTABLE_CALLS
            )
        ):
            found.append(f"{path.name}:{node.lineno}")
    return found


@pytest.mark.parametrize("package", SCANNED)
def test_no_module_level_mutable_state_in_prompt_and_image_paths(package: str) -> None:
    offenders: list[str] = []
    for path in sorted((SRC / package).glob("*.py")):
        offenders += module_level_mutables(path)
    assert offenders == [], f"module-level mutable state found: {offenders}"


def test_the_scanner_itself_detects_mutable_state(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("CACHE = {}\nOTHER: list[int] = []\nX = dict()\nY = (1, 2)\nZ = 'ok'\n")
    assert len(module_level_mutables(bad)) == 3
