"""Test CLI options must reach pytest without losing option values."""

import sys

import pytest
from scripts.test import build_pytest_command


def test_pytest_options_and_paths_are_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "test.py",
            "--fast",
            "packages/data/tests",
            "-k",
            "empty or missing",
            "-n",
            "0",
            "--maxfail=1",
        ],
    )
    command = build_pytest_command()
    assert command[-6:] == [
        "packages/data/tests",
        "-k",
        "empty or missing",
        "-n",
        "0",
        "--maxfail=1",
    ]
    assert "--fast" not in command


def test_fast_lane_expression_is_shared_and_layer_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--fast 与 harness 探针同一表达式，且不含 unit/integration 层级（#330 B1）。"""
    from tooling.quality.test_selection import FAST_LANE_EXPR

    monkeypatch.setattr(sys, "argv", ["test.py", "--fast"])
    command = build_pytest_command()
    marker_index = command.index("-m")
    assert command[marker_index + 1] == FAST_LANE_EXPR
    assert "integration" not in FAST_LANE_EXPR
    assert "unit" not in FAST_LANE_EXPR
    assert "not serial" in FAST_LANE_EXPR
    assert "-v" not in command
    assert "-q" in command


def test_snapshot_modes_use_inline_snapshot_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["test.py", "--snapshot"])
    check_cmd = build_pytest_command()
    assert "--snapshot-update" not in check_cmd
    assert "--inline-snapshot=disable" not in check_cmd
    assert "--inline-snapshot=fix" not in check_cmd
    assert "--inline-snapshot=report" in check_cmd
    assert check_cmd[-5:] == ["-n", "0", "-m", "snapshot", "--strict-markers"]

    monkeypatch.setattr(sys, "argv", ["test.py", "--snapshot-fix"])
    fix_cmd = build_pytest_command()
    assert "--inline-snapshot=fix" in fix_cmd
    assert "--inline-snapshot=report" not in fix_cmd
    assert fix_cmd[-5:] == ["-n", "0", "-m", "snapshot", "--strict-markers"]


def test_default_and_unit_modes_exclude_serial_and_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["test.py"])
    default_cmd = build_pytest_command()
    default_expr = default_cmd[default_cmd.index("-m") + 1]
    for excluded in ("not snapshot", "not sandbox_live", "not serial", "not capacity"):
        assert excluded in default_expr
    assert "-v" in default_cmd

    monkeypatch.setattr(sys, "argv", ["test.py", "--unit"])
    unit_cmd = build_pytest_command()
    unit_expr = unit_cmd[unit_cmd.index("-m") + 1]
    assert "unit" in unit_expr
    for excluded in ("not snapshot", "not sandbox_live", "not serial", "not capacity"):
        assert excluded in unit_expr


def test_quiet_flag_suppresses_default_verbose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for quiet_flag in ("-q", "--quiet"):
        monkeypatch.setattr(sys, "argv", ["test.py", quiet_flag])
        cmd = build_pytest_command()
        assert "-v" not in cmd
        assert quiet_flag in cmd
