"""Unit tests for Phase G0 anti-regression ratchets in package_hygiene."""

from __future__ import annotations

from pathlib import Path

from tooling.quality.package_hygiene import (
    check_exception_hierarchy,
    check_versioned_module_names,
)


def test_exception_hierarchy_ratchet_blocks_new_stdlib_error(tmp_path: Path) -> None:
    src = tmp_path / "packages" / "demo" / "src" / "ditto_demo"
    src.mkdir(parents=True)
    (src / "bad_errors.py").write_text(
        "class RogueError(RuntimeError):\n    pass\n",
        encoding="utf-8",
    )
    errs = check_exception_hierarchy(tmp_path)
    assert len(errs) == 1
    assert "RogueError" in errs[0]


def test_versioned_module_ratchet_blocks_new_v2_and_v3_files(tmp_path: Path) -> None:
    src = tmp_path / "packages" / "demo" / "src" / "ditto_demo"
    src.mkdir(parents=True)
    (src / "service_v2.py").write_text("X = 1\n", encoding="utf-8")
    (src / "service_v3.py").write_text("Y = 2\n", encoding="utf-8")
    (src / "service.py").write_text("Z = 3\n", encoding="utf-8")
    errs = check_versioned_module_names(tmp_path)
    assert len(errs) == 2
    assert any("service_v2.py" in e for e in errs)
    assert any("service_v3.py" in e for e in errs)
