"""Test CLI options must reach pytest without losing option values."""

import sys

import pytest
from scripts.test import (
    _analyze_pit_args,
    build_pit_commands,
    build_pytest_command,
    main,
    run_pit_commands,
)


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
        (["-vn2"], True),
        (["-qn0"], True),
        (["--numprocesses=0"], True),
        (["--junitxml=out.xml"], True),
        (["--junit-xml=out.xml"], True),
        (["--lf"], True),
        (["--last-failed", "--lfnf=none"], True),
        (["-m", "pit and unit"], False),
        (["-qm", "pit"], False),
    ):
        commands = build_pit_commands(extra)
        assert len(commands) == 1, extra
        cmd = commands[0]
        if expect_marker:
            assert cmd[cmd.index("-m") + 1] == "pit"
        else:
            assert "-m" not in cmd or cmd.count("-m") == 1


def test_pit_mode_handles_info_flags_cov_and_option_value_collisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Info flags run single-phase without -m pit; --collect-only keeps -m pit.
    for info_flag in ("--help", "--version", "--markers"):
        cmds = build_pit_commands([info_flag])
        assert cmds == [["pytest", "--import-mode=importlib", info_flag]]
    for collect_flag in ("--collect-only", "--co"):
        cmds = build_pit_commands([collect_flag])
        assert len(cmds) == 1
        assert cmds[0][cmds[0].index("-m") + 1] == "pit"
        assert collect_flag in cmds[0]

    # --cov=<pkg> disables hardcoded --no-cov and runs single-phase.
    cov_cmds = build_pit_commands(["--cov=packages/data"])
    assert len(cov_cmds) == 1
    assert "--no-cov" not in cov_cmds[0]

    # -k packages / -c pyproject.toml must not false-positive as explicit target paths.
    assert _analyze_pit_args(["-k", "packages"]).has_explicit_target is False
    assert _analyze_pit_args(["-c", "pyproject.toml"]).has_explicit_target is False
    assert _analyze_pit_args(["-vv"]).has_verbosity is True
    assert "-q" not in build_pit_commands(["-vv"])[0]

    # Conflicting wrapper flags fail closed with exit code 2.
    monkeypatch.setattr(sys, "argv", ["test.py", "--pit", "--cov"])
    assert main() == 2

    # Single-phase parallel -n 4 gets thread caps; -n 0 does not.
    seen_envs: list[dict[str, str]] = []

    def capture_env(_cmd: list[str], env: dict[str, str]) -> int:
        seen_envs.append(env)
        return 0

    assert (
        run_pit_commands(build_pit_commands(["-n", "4"]), {}, runner=capture_env) == 0
    )
    assert seen_envs[-1]["POLARS_MAX_THREADS"] == "1"
    assert (
        run_pit_commands(build_pit_commands(["-n", "0"]), {}, runner=capture_env) == 0
    )
    assert "POLARS_MAX_THREADS" not in seen_envs[-1]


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
