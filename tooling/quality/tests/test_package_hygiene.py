"""Unit tests for single-package dependency isolation and re-export hygiene."""

from __future__ import annotations

from pathlib import Path

from tooling.quality.package_hygiene import (
    ROOT,
    check_cross_package_exports,
    check_dependency_isolation,
)


def test_real_repository_passes_package_hygiene() -> None:
    assert check_dependency_isolation(ROOT) == []
    assert check_cross_package_exports(ROOT) == []


def test_catches_kernel_third_party_import_and_cvxpy_escape(tmp_path: Path) -> None:
    k = tmp_path / "packages" / "kernel" / "src" / "ditto_kernel" / "leak.py"
    k.parent.mkdir(parents=True)
    k.write_text("from pydantic import BaseModel\n", encoding="utf-8")
    r = tmp_path / "packages" / "risk" / "src" / "ditto_risk" / "opt.py"
    r.parent.mkdir(parents=True)
    r.write_text("import cvxpy\n", encoding="utf-8")
    p = tmp_path / "packages" / "portfolio" / "src" / "ditto_portfolio" / "opt.py"
    p.parent.mkdir(parents=True)
    p.write_text("import cvxpy\n", encoding="utf-8")

    errors = check_dependency_isolation(tmp_path)
    assert any("ditto_kernel" in e and "'pydantic'" in e for e in errors)
    assert any("cvxpy" in e and "risk" in e for e in errors)
    assert not any(e.startswith("packages/portfolio/") for e in errors)


def test_catches_cross_package_reexport_and_unparseable_file(tmp_path: Path) -> None:
    shim = tmp_path / "packages" / "data" / "src" / "ditto_data" / "shim.py"
    shim.parent.mkdir(parents=True)
    shim.write_text(
        "from ditto_kernel.money import Money\n__all__ = ['Money']\n", encoding="utf-8"
    )
    broken = tmp_path / "packages" / "kernel" / "src" / "ditto_kernel" / "broken.py"
    broken.parent.mkdir(parents=True)
    broken.write_text("def (\n", encoding="utf-8")

    assert any("re-exports 'Money'" in e for e in check_cross_package_exports(tmp_path))
    assert any("unparseable" in e for e in check_dependency_isolation(tmp_path))
