"""Owner-package unit tests for `tooling.quality.package_hygiene`."""

from __future__ import annotations

from pathlib import Path

import pytest

from tooling.quality import package_hygiene
from tooling.quality.package_hygiene import (
    _run_all_checks_single_pass,
    check_cross_package_exports,
    check_external_package_metadata,
    check_package_metadata,
    check_stale_cross_package_exports,
)


def test_package_hygiene_works_when_checkout_ancestor_is_named_tests(
    tmp_path: Path,
) -> None:
    """An ancestor directory named ``tests`` must not disable hygiene scans."""
    repo = tmp_path / "tests" / "repo"

    kernel_src = repo / "packages" / "kernel" / "src" / "ditto_kernel"
    kernel_src.mkdir(parents=True)
    (kernel_src / "__init__.py").write_text(
        "__all__ = ['Foo']\nFoo = 1\n", encoding="utf-8"
    )
    (repo / "packages" / "kernel" / "pyproject.toml").write_text(
        '[project]\nname = "ditto-kernel"\ndependencies = []\n',
        encoding="utf-8",
    )

    data_src = repo / "packages" / "data" / "src" / "ditto_data"
    data_src.mkdir(parents=True)
    (data_src / "__init__.py").write_text(
        "import httpx\nfrom ditto_kernel import Foo\n__all__ = ['Foo']\n",
        encoding="utf-8",
    )
    # In-package tests directory under src/ MUST still be ignored
    in_pkg_tests = data_src / "tests"
    in_pkg_tests.mkdir()
    (in_pkg_tests / "helper.py").write_text("import respx\n", encoding="utf-8")
    (repo / "packages" / "data" / "pyproject.toml").write_text(
        '[project]\nname = "ditto-data"\ndependencies = ["unused-pkg"]\n',
        encoding="utf-8",
    )

    reexports = check_cross_package_exports(repo)
    internal = check_package_metadata(repo)
    external = check_external_package_metadata(repo)

    assert any("cross-package re-export 'Foo'" in err for err in reexports)
    assert any("missing dependencies ['ditto-kernel']" in err for err in internal)
    assert any(
        "missing external runtime dependencies ['httpx']" in err for err in external
    )
    assert any(
        "unused external runtime dependencies ['unused-pkg']" in err for err in external
    )
    assert not any("respx" in err for err in external)

    # Single-pass runner must match individual checkers identically
    sp_reexports, sp_stale, sp_internal, sp_external = _run_all_checks_single_pass(repo)
    assert sp_reexports == reexports
    assert sp_stale == []
    assert sp_internal == internal
    assert sp_external == external


def test_stale_cross_package_export_exception_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        package_hygiene,
        "ALLOWED_CROSS_PACKAGE_EXPORTS",
        {
            (
                "packages/data/src/ditto_data/missing.py",
                "Ghost",
                "ditto_kernel.ghost",
            ): "stale test exception"
        },
    )
    errors = check_stale_cross_package_exports(tmp_path)
    assert any("missing file" in err for err in errors)
