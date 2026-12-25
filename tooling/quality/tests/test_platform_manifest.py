"""Tests for cross-platform smoke manifest liveness and collection precheck."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from tooling.quality import platform_manifest as pm
from tooling.quality.platform_manifest import (
    extract_platform_targets,
    validate_platform_manifest,
)

ROOT = Path(__file__).resolve().parents[3]
_PLAYWRIGHT_CLI = ROOT / "node_modules/@playwright/test/cli.js"


def _write_minimal_repo(
    root: Path,
    *,
    native_cmd: str,
    unit_cmd: str,
    webkit_cmd: str = (
        "uv run --no-sync python -m tooling.dev.system_tests "
        "--project webkit --lane today-markets-v2 --workers 1"
    ),
    spec_content: str = (
        "import { test } from '@playwright/test';\ntest('smoke', async () => {});\n"
    ),
) -> None:
    (root / "Taskfile.yml").write_text(
        "version: '3'\n"
        "tasks:\n"
        "  platform-native-test:\n"
        f"    cmds:\n      - {native_cmd}\n"
        "  platform-backend-unit:\n"
        f"    cmds:\n      - {unit_cmd}\n"
        "  platform-api-smoke:\n"
        "    cmds:\n      - uv run --no-sync python -m tooling.dev.platform_smoke\n"
        "  verify-macos:\n"
        "    cmds:\n      - uv run --no-sync python -m tooling.dev.verify_macos\n",
        encoding="utf-8",
    )
    wf_dir = root / ".github/workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    (wf_dir / "deep-ci.yml").write_text(
        "name: Deep CI\n"
        "jobs:\n"
        "  platform-smoke:\n"
        "    runs-on: macos-15\n"
        "    steps:\n"
        "      - uses: ./.github/actions/verify-macos-platform\n"
        "      - name: macOS WebKit smoke\n"
        f"        run: {webkit_cmd}\n",
        encoding="utf-8",
    )
    (wf_dir / "platform-macos.yml").write_text(
        "name: macOS Platform\n"
        "jobs:\n"
        "  platform-smoke:\n"
        "    runs-on: macos-15\n"
        "    steps:\n"
        "      - uses: ./.github/actions/verify-macos-platform\n",
        encoding="utf-8",
    )
    act_dir = root / ".github/actions/verify-macos-platform"
    act_dir.mkdir(parents=True, exist_ok=True)
    (act_dir / "action.yml").write_text(
        "name: verify\nruns:\n  using: composite\n  steps:\n"
        "    - shell: bash\n      run: task verify-macos\n",
        encoding="utf-8",
    )
    (root / "tooling/dev").mkdir(parents=True, exist_ok=True)
    (root / "tooling/dev/platform_smoke.py").write_text("# smoke\n", encoding="utf-8")
    (root / "tooling/dev/verify_macos.py").write_text("# verify\n", encoding="utf-8")
    (root / "tests/system").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        ROOT / "tests/system/playwright.config.ts",
        root / "tests/system/playwright.config.ts",
    )
    (root / "tests/system/today-markets-v2.spec.ts").write_text(
        spec_content, encoding="utf-8"
    )
    if (root / "node_modules").exists() is False and (ROOT / "node_modules").is_dir():
        (root / "node_modules").symlink_to(ROOT / "node_modules")


def test_real_repo_platform_manifest_targets_exist_and_collect_non_empty() -> None:
    targets = extract_platform_targets(ROOT)
    assert targets == pm.MACOS_PLATFORM_SUITE
    by_task = {t.task_name: t for t in targets}
    assert "platform-native-test" in by_task
    assert "platform-backend-unit" in by_task
    assert "platform-smoke:webkit" in by_task

    unit_targets = set(by_task["platform-backend-unit"].targets)
    assert (
        "packages/analysis/tests/unit/test_artifact_file_primitives_unit.py"
        not in unit_targets
    )
    assert (
        "packages/analysis/tests/unit/test_artifact_service_unit.py" not in unit_targets
    )
    assert {
        "packages/platform/tests/unit/util/test_io_unit.py",
        "packages/platform/tests/unit/util/test_io_bytes_edges_unit.py",
        "packages/platform/tests/unit/storage/test_parquet_write_unit.py",
        "packages/platform/tests/unit/storage/test_workstation_backup_unit.py",
    } <= unit_targets

    assert validate_platform_manifest(ROOT, collect=True) == []


def test_single_source_suite_parity_rejects_drift_and_missing_platform_macos(
    tmp_path: Path,
) -> None:
    _write_minimal_repo(
        tmp_path,
        native_cmd="uv run --no-sync pytest tests/test_ok.py -q -n0 --no-cov",
        unit_cmd="uv run --no-sync pytest tests/test_ok.py -q -n0 --no-cov",
    )
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests/test_ok.py").write_text("def test_ok(): pass\n", "utf-8")
    (tmp_path / ".github/workflows/platform-macos.yml").unlink()
    drift_errors = validate_platform_manifest(tmp_path, collect=False)
    assert any(
        "missing .github/workflows/platform-macos.yml" in e for e in drift_errors
    )
    assert any("drifted from MACOS_PLATFORM_SUITE" in err for err in drift_errors)


def test_platform_manifest_rejects_missing_files_dirs_nodeids_and_unknown_lane(
    tmp_path: Path,
) -> None:
    _write_minimal_repo(
        tmp_path,
        native_cmd=(
            "uv run --no-sync pytest tests/test_ok.py tests/deleted_dir -q -n0 --no-cov"
        ),
        unit_cmd=(
            "uv run --no-sync pytest tests/test_ok.py "
            "packages/analysis/tests/unit/deleted_test.py "
            "tests/test_ok.py::test_nonexistent -k test_ignored.py -q -n0 --no-cov"
        ),
        webkit_cmd=(
            "uv run --no-sync python -m tooling.dev.system_tests "
            "--project webkit --lane nonexistent-lane --workers 1"
        ),
    )
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests/test_ok.py").write_text(
        "def test_pass(): assert True\n", "utf-8"
    )
    (tmp_path / "tooling/dev/platform_smoke.py").unlink()

    errors = validate_platform_manifest(tmp_path, collect=False)
    assert any("deleted_dir" in err for err in errors)
    assert any("deleted_test.py" in err for err in errors)
    assert any("nonexistent-lane" in err for err in errors)
    assert any("platform_smoke" in err for err in errors)
    assert not any("test_ignored.py" in err for err in errors)


def test_platform_manifest_collect_rejects_empty_pytest_strict_marker_and_empty_spec(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_minimal_repo(
        tmp_path,
        native_cmd="uv run --no-sync pytest ./tests/test_ok.py -q -n0 --no-cov",
        unit_cmd=(
            "uv run --no-sync pytest tests/test_ok.py tests/test_empty.py "
            "-q -n0 --no-cov"
        ),
        spec_content="// empty spec with zero Playwright tests\n",
    )
    monkeypatch.setattr(pm, "MACOS_PLATFORM_SUITE", extract_platform_targets(tmp_path))
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests/test_ok.py").write_text(
        "def test_pass(): assert True\n", "utf-8"
    )
    (tmp_path / "tests/test_empty.py").write_text("# no tests here\n", "utf-8")

    errors = validate_platform_manifest(
        tmp_path,
        collect=True,
        python_executable=sys.executable,
        playwright_cli=_PLAYWRIGHT_CLI,
    )
    assert any("test_empty.py" in err for err in errors)
    assert any("today-markets-v2.spec.ts" in err for err in errors)

    # Unregistered marker must fail collection under --strict-markers.
    (tmp_path / "tests/test_empty.py").write_text(
        "import pytest\n@pytest.mark.unregistered_typo\ndef test_x(): pass\n",
        "utf-8",
    )
    marker_errors = validate_platform_manifest(
        tmp_path,
        collect=True,
        python_executable=sys.executable,
        playwright_cli=_PLAYWRIGHT_CLI,
    )
    assert any("pytest collection failed" in err for err in marker_errors)

    # Fix both pytest file and Playwright spec -> CLI exits 0.
    (tmp_path / "tests/test_empty.py").write_text(
        "def test_now_present(): assert 1 == 1\n", "utf-8"
    )
    (tmp_path / "tests/system/today-markets-v2.spec.ts").write_text(
        "import { test } from '@playwright/test';\ntest('smoke', async () => {});\n",
        "utf-8",
    )
    ok_rc = pm.main(["--root", str(tmp_path), "--collect", "--python", sys.executable])
    assert ok_rc == 0
    assert "passed" in capsys.readouterr().out
