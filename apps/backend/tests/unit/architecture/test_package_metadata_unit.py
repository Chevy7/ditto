"""Package hygiene and runtime version governance tests."""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

from tooling.quality.package_hygiene import (
    check_cross_package_exports,
    check_dependency_isolation,
)

_SCRIPT = (
    Path(__file__).resolve().parents[5]
    / "scripts"
    / "architecture"
    / "check_architecture_smells.py"
)


def _load_checker() -> Any:
    spec = spec_from_file_location("check_architecture_smells", _SCRIPT)
    if spec is None or spec.loader is None:
        msg = f"Cannot load {_SCRIPT}"
        raise ImportError(msg)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_mod = _load_checker()


def test_single_package_hygiene_passes() -> None:
    errors = [
        *check_dependency_isolation(Path.cwd()),
        *check_cross_package_exports(Path.cwd()),
    ]
    assert errors == [], "\n".join(errors)


def test_runtime_package_versions_removed() -> None:
    result: list[str] = _mod.check_runtime_package_versions_removed(Path.cwd())
    assert result == [], "\n".join(result)
