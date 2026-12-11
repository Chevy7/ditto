"""Test CLI options must reach pytest without losing option values."""

import sys

import pytest
from scripts.test import build_pit_commands, build_pytest_command, run_pit_commands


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


def test_pit_mode_splits_parallel_and_serial_by_default() -> None:
    commands = build_pit_commands(["packages/data/tests", "--maxfail=1"])
    assert len(commands) == 2
    parallel_cmd, serial_cmd = commands
    assert parallel_cmd[parallel_cmd.index("-m") + 1] == "pit and not serial"
    assert parallel_cmd[parallel_cmd.index("-n") + 1] == "auto"
    assert "--maxfail=1" in parallel_cmd
    assert serial_cmd[serial_cmd.index("-m") + 1] == "pit and serial"
    assert serial_cmd[serial_cmd.index("-n") + 1] == "0"
    assert "--maxfail=1" in serial_cmd

    scoped = build_pit_commands(
        ["-k", "future"],
        parallel_targets=["packages/data/tests/test_a.py"],
        serial_targets=[],
    )
    assert len(scoped) == 1
    assert scoped[0][-1] == "packages/data/tests/test_a.py"
    assert scoped[0][scoped[0].index("-m") + 1] == "pit and not serial"

    assert build_pit_commands([], parallel_targets=[], serial_targets=[]) == []
    assert run_pit_commands([], {}) == 5


def test_pit_mode_respects_explicit_worker_marker_or_junit_overrides() -> None:
    for extra, expect_marker in (
        (["-n0"], True),
        (["-n", "2"], True),
        (["--numprocesses=0"], True),
        (["--junitxml=out.xml"], True),
        (["-m", "pit and unit"], False),
    ):
        commands = build_pit_commands(extra)
        assert len(commands) == 1, extra
        cmd = commands[0]
        if expect_marker:
            assert cmd[cmd.index("-m") + 1] == "pit"
        else:
            assert cmd.count("-m") == 1


@pytest.mark.parametrize(
    ("codes", "expected"),
    [
        ([0, 0], 0),
        ([0, 5], 0),
        ([5, 0], 0),
        ([5, 5], 5),
        ([1, 0], 1),
        ([0, 1], 1),
        ([5, 2], 2),
    ],
)
def test_run_pit_commands_exit_code_matrix(codes: list[int], expected: int) -> None:
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], _env: dict[str, str]) -> int:
        idx = len(calls)
        calls.append(cmd)
        return codes[idx]

    commands = build_pit_commands([])
    assert run_pit_commands(commands, {}, runner=fake_runner) == expected
    if codes[0] not in {0, 5}:
        assert len(calls) == 1
    else:
        assert len(calls) == 2
