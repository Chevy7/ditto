"""No hidden cross-package re-export debt."""

from __future__ import annotations

from pathlib import Path

from tooling.quality.package_hygiene import (
    check_cross_package_exports,
    check_stale_cross_package_exports,
)


def test_no_unapproved_cross_package_reexports() -> None:
    errors: list[str] = check_cross_package_exports(Path.cwd())
    assert errors == [], "\n".join(errors)


def test_no_stale_cross_package_export_exceptions() -> None:
    errors: list[str] = check_stale_cross_package_exports(Path.cwd())
    assert errors == [], "\n".join(errors)
