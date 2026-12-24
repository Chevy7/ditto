"""Test CLI options and PIT lane orchestration in `scripts/test.py`."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from scripts.test import (
    _analyze_pit_args,
    _discover_pit_file_groups,
    _discover_snapshot_files,
    build_pit_commands,
    build_pytest_command,
    main,
    run_pit_commands,
)
from tooling.quality.test_selection import FAST_LANE_EXPR


def test_pytest_forwarding_fast_snapshot_and_layer_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fl = "test.py --fast packages/data/tests -k x -n 0 --maxfail=1"
    monkeypatch.setattr(sys, "argv", fl.split())
    cmd = build_pytest_command()
    assert cmd[-6:] == ["packages/data/tests", "-k", "x", "-n", "0", "--maxfail=1"]
    assert cmd[cmd.index("-m") + 1] == FAST_LANE_EXPR
    assert "not serial" in FAST_LANE_EXPR
    assert "integration" not in FAST_LANE_EXPR
    assert "-q" in cmd
    assert "-v" not in cmd

    for flag, snap in (("--snapshot", "report"), ("--snapshot-fix", "fix")):
        monkeypatch.setattr(sys, "argv", ["test.py", flag])
        sc = build_pytest_command()
        assert f"--inline-snapshot={snap}" in sc
        assert sc[-5:] == ["-n", "0", "-m", "snapshot", "--strict-markers"]

    for argv, must_in in (
        (["test.py"], ("not snapshot", "not serial", "not capacity")),
        (["test.py", "--unit"], ("unit", "not serial", "not capacity")),
        (["test.py", "--integration"], ("integration", "not capacity")),
    ):
        monkeypatch.setattr(sys, "argv", argv)
        expr = build_pytest_command()[build_pytest_command().index("-m") + 1]
        assert all(tok in expr for tok in must_in)

    for qf in ("-q", "--quiet"):
        monkeypatch.setattr(sys, "argv", ["test.py", qf])
        c = build_pytest_command()
        assert qf in c
        assert "-v" not in c

    monkeypatch.setattr(
        sys, "argv", ["test.py", "--fast", "--cov=packages/risk/src/ditto_risk"]
    )
    cov_fast = build_pytest_command()
    assert "--no-cov" not in cov_fast
    assert "--cov=packages/risk/src/ditto_risk" in cov_fast


def test_pit_commands_overrides_info_flags_and_exit_matrix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    par, ser = build_pit_commands(["packages/data/tests", "--maxfail=1"])
    assert (par[par.index("-m") + 1], par[par.index("-n") + 1]) == (
        "pit and not serial",
        "auto",
    )
    assert (ser[ser.index("-m") + 1], ser[ser.index("-n") + 1]) == (
        "pit and serial",
        "0",
    )
    assert build_pit_commands([], parallel_targets=[], serial_targets=[]) == []
    assert run_pit_commands([], {}) == 5

    for extra, exp_m in (
        (["-n0"], True),
        (["-n", "2"], True),
        (["--junitxml=out.xml"], True),
        (["--lf"], True),
        (["-m", "pit and unit"], False),
    ):
        cmds = build_pit_commands(extra)
        assert len(cmds) == 1
        assert (
            (cmds[0][cmds[0].index("-m") + 1] == "pit")
            if exp_m
            else (cmds[0].count("-m") <= 1)
        )

    for info in ("--help", "--version", "--markers"):
        assert build_pit_commands([info]) == [
            ["pytest", "--import-mode=importlib", info]
        ]
    assert "--no-cov" not in build_pit_commands(["--cov=packages/data"])[0]
    assert not _analyze_pit_args(["-k", "packages"]).has_explicit_target
    assert not _analyze_pit_args(["-c", "pyproject.toml"]).has_explicit_target
    assert "-q" not in build_pit_commands(["-vv"])[0]
    assert build_pit_commands(["--maxprocesses=2"])[0].count("--maxprocesses=4") == 0

    monkeypatch.setattr(sys, "argv", ["test.py", "--pit", "--cov"])
    assert main() == 2

    seen_envs: list[dict[str, str]] = []
    assert (
        run_pit_commands(
            build_pit_commands(["-n", "4"]),
            {},
            runner=lambda _c, e: (seen_envs.append(e), 0)[1],
        )
        == 0
    )
    assert seen_envs[-1]["POLARS_MAX_THREADS"] == "1"
    assert (
        run_pit_commands(
            build_pit_commands(["-n", "0"]),
            {},
            runner=lambda _c, e: (seen_envs.append(e), 0)[1],
        )
        == 0
    )
    assert "POLARS_MAX_THREADS" not in seen_envs[-1]

    for codes, exp in (
        ([0, 0], 0),
        ([0, 5], 0),
        ([5, 0], 0),
        ([5, 5], 5),
        ([1, 0], 1),
        ([5, 2], 2),
    ):
        it = iter(codes)
        assert (
            run_pit_commands(
                build_pit_commands([]), {}, runner=lambda _c, _e, i=it: next(i)
            )
            == exp
        )


def test_discover_pit_file_groups_handles_opt_out_dynamic_and_ancestors(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\n"
        'testpaths = ["packages/*/tests", "apps/*/tests", "integration"]\n',
        "utf-8",
    )
    pit = "import pytest\n@pytest.mark.pit\ndef test_p(): pass\n"
    files = {
        "packages/data/tests/unit/test_pit_u.py": pit,
        "packages/data/tests/unit/test_dyn.py": "from h import M\npytestmark = M\n",
        "packages/data/tests/unit/test_alias_pit.py": (
            "from pytest import mark as m\n@m.pit\ndef test_a(): pass\n"
        ),
        "packages/data/tests/unit/test_getattr_ser.py": (
            "import pytest\n@pytest.mark.pit\n"
            '@getattr(pytest.mark, "serial")\ndef test_g(): pass\n'
        ),
        "packages/data/tests/unit/test_no.py": (
            "import pytest\npytestmark = [pytest.mark.unit]\n"
        ),
        "packages/application/tests/integration/test_opt.py": pit,
        "packages/application/tests/integration/conftest.py": "# serial comment only\n",
        "packages/data/tests/unit/hooked/conftest.py": (
            "def pytest_collection_modifyitems(items):\n    helper(items)\n"
        ),
        "packages/data/tests/unit/hooked/test_h.py": "def test_h(): pass\n",
        "apps/backend/tests/integration/test_ser.py": pit,
        "integration/suite/test_out.py": pit,
        "packages/integration/tests/unit/test_above.py": pit,
    }
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, "utf-8")
    assert _discover_pit_file_groups(tmp_path) == (
        [
            "integration/suite/test_out.py",
            "packages/application/tests/integration/test_opt.py",
            "packages/data/tests/unit/hooked/test_h.py",
            "packages/data/tests/unit/test_alias_pit.py",
            "packages/data/tests/unit/test_dyn.py",
            "packages/data/tests/unit/test_getattr_ser.py",
            "packages/data/tests/unit/test_pit_u.py",
            "packages/integration/tests/unit/test_above.py",
        ],
        [
            "apps/backend/tests/integration/test_ser.py",
            "packages/data/tests/unit/hooked/test_h.py",
            "packages/data/tests/unit/test_dyn.py",
            "packages/data/tests/unit/test_getattr_ser.py",
        ],
    )


def test_discover_snapshot_files_narrows_candidates_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["packages/*/tests"]\n',
        "utf-8",
    )
    snap_path = "packages/backtest/tests/integration/test_golden.py"
    other_path = "packages/backtest/tests/unit/test_other.py"
    for rel, body in (
        (snap_path, "import pytest\n@pytest.mark.snapshot\ndef test_g(): pass\n"),
        (other_path, "def test_o(): pass\n"),
    ):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, "utf-8")

    assert _discover_snapshot_files(tmp_path) == [snap_path]
    monkeypatch.setattr(sys, "argv", ["test.py", "--snapshot", "-q"])
    assert build_pytest_command(snapshot_targets=[snap_path])[-1] == snap_path

    # Root conftest dynamically assigning snapshot must fail closed (None -> full scan).
    (tmp_path / "conftest.py").write_text(
        "def pytest_collection_modifyitems(items): pass\n", "utf-8"
    )
    assert _discover_snapshot_files(tmp_path) is None
