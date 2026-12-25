"""Dependency isolation guards for single-package Ditto.

Enforces kernel stdlib-only and cvxpy portfolio-only boundaries.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tooling.quality.package_hygiene import check_dependency_isolation


@pytest.mark.timeout(30)
def test_repo_dependency_isolation_passes() -> None:
    assert check_dependency_isolation(Path.cwd()) == []


def test_ditto_kernel_rejects_third_party_import(tmp_path: Path) -> None:
    src = tmp_path / "packages" / "kernel" / "src" / "ditto_kernel" / "bad.py"
    src.parent.mkdir(parents=True)
    src.write_text("import polars\n", encoding="utf-8")

    errors = check_dependency_isolation(tmp_path)
    assert any("ditto_kernel" in err and "'polars'" in err for err in errors)


def test_cvxpy_forbidden_outside_ditto_portfolio(tmp_path: Path) -> None:
    src = tmp_path / "packages" / "strategy" / "src" / "ditto_strategy" / "bad.py"
    src.parent.mkdir(parents=True)
    src.write_text("import cvxpy as cp\n", encoding="utf-8")

    errors = check_dependency_isolation(tmp_path)
    assert any("cvxpy" in err and "strategy" in err for err in errors)


def test_cvxpy_allowed_inside_ditto_portfolio(tmp_path: Path) -> None:
    src = tmp_path / "packages" / "portfolio" / "src" / "ditto_portfolio" / "ok.py"
    src.parent.mkdir(parents=True)
    src.write_text("import cvxpy as cp\n", encoding="utf-8")

    assert check_dependency_isolation(tmp_path) == []
