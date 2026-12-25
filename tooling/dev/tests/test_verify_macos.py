"""Tests for unified isolated macOS platform runner (`task verify-macos`)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from tooling.dev import verify_macos as vm
from tooling.quality.platform_manifest import (
    MACOS_PLATFORM_SUITE,
    MACOS_SINGLE_THREAD_ENV,
)


def _setup_fake_repo(root: Path) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "uv.lock").write_bytes(b"version = 1\n")
    (root / "package.json").write_text('{"version": "0.1.0"}\n', encoding="utf-8")
    (root / "contracts/openapi").mkdir(parents=True, exist_ok=True)
    (root / "contracts/openapi/v1.json").write_text('{"openapi":"3.1.0"}\n', "utf-8")
    return {
        "DITTO_PRODUCT_VERSION": "0.1.0",
        "DITTO_GIT_SHA": "a" * 40,
        "DITTO_API_CONTRACT_VERSION": "v1",
        "DITTO_API_CONTRACT_SHA256": "b" * 64,
    }


def test_build_isolated_macos_env_scrubs_secrets_and_protects_user_state(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    real_state = fake_home / ".local/state/ditto"
    real_state.mkdir(parents=True)

    ambient = {
        "HOME": str(fake_home),
        "PATH": "/usr/bin:/bin",
        "TUSHARE_TOKEN": "live-secret",
        "FRED_API_KEY": "fred-secret",
        "GH_TOKEN": "gh-secret",
        "DITTO_DATA_ROOT": str(real_state),
        "DATA_ROOT": str(real_state),
        "DITTO_WORKSTATION_SQLITE_PATH": str(
            real_state / "workstation/workstation.sqlite"
        ),
        "DITTO_STATE_DIR": str(real_state),
        "DITTO_CONFIG_DIR": str(fake_home / ".config/ditto"),
    }
    env = vm.build_isolated_macos_env(tmp_path / "sandbox", ambient)
    for secret_key in (
        "TUSHARE_TOKEN",
        "FRED_API_KEY",
        "GH_TOKEN",
        "DITTO_DATA_ROOT",
        "DATA_ROOT",
        "DITTO_WORKSTATION_SQLITE_PATH",
    ):
        assert secret_key not in env
    assert Path(env["DITTO_STATE_DIR"]).is_relative_to((tmp_path / "sandbox").resolve())
    assert Path(env["DITTO_CONFIG_DIR"]).is_relative_to(
        (tmp_path / "sandbox").resolve()
    )
    for thread_key, expected_val in MACOS_SINGLE_THREAD_ENV.items():
        assert env[thread_key] == expected_val
    assert env["DITTO_ALLOW_REAL_DATA"] == "0"
    vm.assert_isolated_from_user_state(env, home=fake_home)

    # Validates against env["HOME"] even when home=None and HOME != Path.home().
    with pytest.raises(vm.MacOSVerificationError, match="overlaps protected"):
        vm.assert_isolated_from_user_state(
            {
                **env,
                "DITTO_WORKSTATION_SQLITE_PATH": str(
                    real_state / "workstation/workstation.sqlite"
                ),
            }
        )
    with pytest.raises(vm.MacOSVerificationError, match="overlaps protected"):
        vm.assert_isolated_from_user_state(
            {**env, "DITTO_STATE_ROOT": str(real_state / "sub")},
            home=fake_home,
        )
    with pytest.raises(vm.MacOSVerificationError, match="DITTO_ALLOW_REAL_DATA"):
        vm.assert_isolated_from_user_state(
            {**env, "DITTO_ALLOW_REAL_DATA": "1"},
            home=fake_home,
        )


def test_run_verify_macos_executes_four_checks_writes_receipt_and_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    cohort = _setup_fake_repo(repo)
    monkeypatch.setattr(vm.sup, "development_cohort_environment", lambda _r: cohort)

    # Non-darwin hosts fail closed unless --allow-non-darwin / require_darwin=False.
    monkeypatch.setattr(vm.sys, "platform", "linux")
    with pytest.raises(vm.MacOSVerificationError, match="requires macOS"):
        vm.run_verify_macos(repo, require_darwin=True)
    assert vm.main(["--root", str(repo)]) == 1
    assert "requires macOS" in capsys.readouterr().err

    seen_cmds: list[list[str]] = []
    seen_envs: list[dict[str, str]] = []

    def _passing_runner(cmd: Sequence[str], _cwd: Path, env: Mapping[str, str]) -> int:
        seen_cmds.append(list(cmd))
        seen_envs.append(dict(env))
        return 0

    receipt_file = tmp_path / "out/receipt.json"
    receipt = vm.run_verify_macos(
        repo,
        receipt_path=receipt_file,
        require_darwin=False,
        python_executable="/venv/bin/python",
        runner=_passing_runner,
    )
    assert receipt["schema"] == vm.RECEIPT_SCHEMA
    assert receipt["status"] == "passed"
    assert receipt["git_sha"] == "a" * 40
    assert [c["name"] for c in receipt["checks"]] == [
        e.task_name for e in MACOS_PLATFORM_SUITE
    ]
    assert len(seen_cmds) == 4
    assert seen_cmds[2] == ["/venv/bin/python", "-m", "tooling.dev.platform_smoke"]
    assert seen_cmds[3] == [
        "/venv/bin/python",
        "-m",
        "tooling.dev.system_tests",
        "--project",
        "webkit",
        "--lane",
        "today-markets-v2",
        "--workers",
        "1",
    ]
    assert all(e["POLARS_MAX_THREADS"] == "1" for e in seen_envs)
    assert json.loads(receipt_file.read_text("utf-8"))["status"] == "passed"

    # Non-zero step exit code fails fast, records failed receipt, and stops later steps.
    fail_receipt = tmp_path / "out/fail-receipt.json"
    call_count = 0

    def _failing_second_runner(
        _cmd: Sequence[str], _cwd: Path, _env: Mapping[str, str]
    ) -> int:
        nonlocal call_count
        call_count += 1
        return 2 if call_count == 2 else 0

    with pytest.raises(vm.MacOSVerificationError, match="platform-backend-unit"):
        vm.run_verify_macos(
            repo,
            receipt_path=fail_receipt,
            require_darwin=False,
            runner=_failing_second_runner,
        )
    assert call_count == 2
    failed_doc = json.loads(fail_receipt.read_text("utf-8"))
    assert failed_doc["status"] == "failed"
    assert len(failed_doc["checks"]) == 2
    assert failed_doc["checks"][1]["status"] == "failed"

    # Default JUnit verification fails closed if pytest exits 0 with skipped/0 cases.
    def _fake_subproc_empty_junit(cmd: list[str], **_kwargs: object) -> object:
        for arg in cmd:
            if arg.startswith("--junitxml="):
                jp = Path(arg.removeprefix("--junitxml="))
                root_el = ET.Element("testsuites")
                ET.SubElement(
                    root_el,
                    "testsuite",
                    {"tests": "0", "errors": "0", "failures": "0", "skipped": "0"},
                )
                jp.write_text(ET.tostring(root_el, encoding="unicode"), "utf-8")

        class _Proc:
            returncode = 0

        return _Proc()

    monkeypatch.setattr(vm.subprocess, "run", _fake_subproc_empty_junit)
    with pytest.raises(vm.MacOSVerificationError, match="JUnit proof failed"):
        vm.run_verify_macos(repo, require_darwin=False)
