"""Unit tests for src ``__init__.py`` ``__all__`` coverage architecture check."""

from __future__ import annotations

from pathlib import Path

from scripts.architecture import check_architecture_smells as _module

_MODULE = _module


def _write_init(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_flags_init_without_dunder_all(tmp_path: Path) -> None:
    check = _MODULE.check_missing_dunder_all
    _write_init(
        tmp_path / "packages" / "demo" / "src" / "demo_pkg" / "__init__.py",
        '"""Demo package without explicit surface."""\n',
    )

    errors = check(tmp_path)

    assert any("missing __all__ declaration" in error for error in errors)


def test_accepts_init_with_assign_dunder_all(tmp_path: Path) -> None:
    check = _MODULE.check_missing_dunder_all
    _write_init(
        tmp_path / "packages" / "demo" / "src" / "demo_pkg" / "__init__.py",
        '"""Demo."""\n\n__all__ = ["Thing"]\n',
    )

    assert check(tmp_path) == []


def test_accepts_init_with_annotated_dunder_all(tmp_path: Path) -> None:
    check = _MODULE.check_missing_dunder_all
    _write_init(
        tmp_path / "packages" / "demo" / "src" / "demo_pkg" / "__init__.py",
        '"""Demo."""\n\n__all__: list[str] = []\n',
    )

    assert check(tmp_path) == []


def test_flags_apps_backend_init_without_dunder_all(tmp_path: Path) -> None:
    check = _MODULE.check_missing_dunder_all
    _write_init(
        tmp_path / "apps" / "backend" / "src" / "ditto_apps" / "__init__.py",
        '"""Apps package without explicit surface."""\n',
    )

    errors = check(tmp_path)

    assert any("apps/backend/src/ditto_apps/__init__.py" in error for error in errors)


def test_real_repo_has_full_dunder_all_coverage() -> None:
    """Baseline guard: every src ``__init__.py`` declares ``__all__``."""
    check = _MODULE.check_missing_dunder_all

    assert check() == []
