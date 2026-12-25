"""Tests for system-E2E lane groups and fail-closed CI manifest verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tooling.ci.system_e2e_groups import (
    GROUPS_BY_NAME,
    SCHEMA,
    SYSTEM_E2E_GROUPS,
    GroupManifestError,
    LaneGroup,
    main,
    select_highest_attempt_group_manifests,
    validate_system_e2e_groups,
    verify_group_manifests,
)
from tooling.dev.system_tests import FIXTURE_LANES

ALL_LANES = {"primary"} | {ln.name for ln in FIXTURE_LANES}


def _write_valid_manifests(directory: Path, commit: str = "abc123") -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for grp in SYSTEM_E2E_GROUPS:
        payload = {
            "schema": SCHEMA,
            "commit": commit,
            "group": grp.name,
            "workers": grp.workers,
            "lanes": list(grp.lanes),
            "passed": list(grp.lanes),
            "failed": [],
        }
        (directory / f"manifest-{grp.name}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )


def test_validate_system_e2e_groups_rejects_drifts_and_isolation_violations() -> None:
    validate_system_e2e_groups(ALL_LANES)

    with pytest.raises(ValueError, match="duplicate system-E2E group name"):
        validate_system_e2e_groups(
            {"primary", "a"},
            (LaneGroup("dup", ("primary",), 1), LaneGroup("dup", ("a",), 1)),
        )

    with pytest.raises(ValueError, match="duplicate lanes"):
        validate_system_e2e_groups(
            {"primary", "a"},
            (LaneGroup("g1", ("primary",), 1), LaneGroup("g2", ("a", "a"), 1)),
        )

    with pytest.raises(ValueError, match="coverage drift"):
        validate_system_e2e_groups(ALL_LANES, SYSTEM_E2E_GROUPS[:-1])

    with pytest.raises(ValueError, match="today-markets-v2 must run in a serial"):
        validate_system_e2e_groups(
            {"primary", "today-markets-v2"},
            (
                LaneGroup("primary", ("primary",), 1),
                LaneGroup("perf", ("today-markets-v2",), 2),
            ),
        )

    with pytest.raises(ValueError, match="primary lane must run isolated"):
        validate_system_e2e_groups(
            {"primary", "other"},
            (LaneGroup("primary", ("primary", "other"), 1),),
        )


def test_verify_group_manifests_passes_and_fails_closed_on_every_tamper(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mdir = tmp_path / "manifests"
    _write_valid_manifests(mdir, commit="deadbeef")

    res = verify_group_manifests(mdir, commit="deadbeef")
    assert res == {"groups": 4, "lanes": len(ALL_LANES), "commit": "deadbeef"}
    assert main(["verify", "--dir", str(mdir), "--commit", "deadbeef"]) == 0
    assert json.loads(capsys.readouterr().out) == res

    # Stale commit fails closed.
    with pytest.raises(GroupManifestError, match="stale commit"):
        verify_group_manifests(mdir, commit="other")
    assert main(["verify", "--dir", str(mdir), "--commit", "other"]) == 1
    assert "stale commit" in capsys.readouterr().err

    # Empty commit fails closed.
    with pytest.raises(GroupManifestError, match="non-empty"):
        verify_group_manifests(mdir, commit="   ")

    # Missing directory fails closed.
    with pytest.raises(GroupManifestError, match="does not exist"):
        verify_group_manifests(tmp_path / "missing", commit="deadbeef")

    # Extra rogue file fails closed.
    rogue = mdir / "extra.json"
    rogue.write_text("{}", encoding="utf-8")
    with pytest.raises(GroupManifestError, match="manifest file set mismatch"):
        verify_group_manifests(mdir, commit="deadbeef")
    rogue.unlink()

    # Symlink manifest fails closed.
    mp = mdir / "manifest-markets-perf.json"
    real_copy = tmp_path / "real-markets-perf.json"
    real_copy.write_text(mp.read_text("utf-8"), encoding="utf-8")
    mp.unlink()
    mp.symlink_to(real_copy)
    with pytest.raises(GroupManifestError, match="not a regular file"):
        verify_group_manifests(mdir, commit="deadbeef")
    mp.unlink()
    mp.write_text(real_copy.read_text("utf-8"), encoding="utf-8")

    # Corrupted fields fail closed.
    base = json.loads(mp.read_text("utf-8"))
    for mutation, match in (
        ({**base, "schema": "wrong"}, "invalid schema"),
        ({**base, "group": "other"}, "group mismatch"),
        ({**base, "failed": ["today-markets-v2"]}, "failed or malformed"),
        ({**base, "workers": True}, "invalid workers"),
        ({**base, "workers": 2}, "isolated group"),
        ({**base, "passed": base["passed"][:-1]}, "passed lanes mismatch"),
        ({**base, "lanes": base["lanes"][:-1]}, "executed lanes mismatch"),
    ):
        mp.write_text(json.dumps(mutation), encoding="utf-8")
        with pytest.raises(GroupManifestError, match=match):
            verify_group_manifests(mdir, commit="deadbeef")

    # Missing one manifest fails closed.
    mp.unlink()
    with pytest.raises(GroupManifestError, match="manifest file set mismatch"):
        verify_group_manifests(mdir, commit="deadbeef")


def test_select_highest_attempt_group_manifests_isolates_attempts_and_blocks_fallback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    attempts_dir = tmp_path / "e2e-attempts"
    out_dir = tmp_path / "e2e-staged"
    attempts_dir.mkdir()

    def _stage_group(
        g: LaneGroup,
        attempt: int,
        *,
        status: str | None = "passed",
        commit: str = "sha230",
        failed: list[str] | None = None,
    ) -> Path:
        gdir = attempts_dir / f"system-e2e-manifest-{g.name}-51700-a{attempt}"
        gdir.mkdir(parents=True, exist_ok=True)
        payload: dict[str, object] = {
            "schema": SCHEMA,
            "commit": commit,
            "run_attempt": attempt,
            "group": g.name,
            "project": "chromium",
            "workers": g.workers,
            "lanes": list(g.lanes),
            "passed": [] if failed else list(g.lanes),
            "failed": failed or [],
        }
        if status is not None:
            payload["status"] = status
        (gdir / f"manifest-{g.name}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        return gdir

    # Symmetric nested directory guard rejects attempts_dir inside output_dir
    # before shutil.rmtree(output_dir) can destroy attempts_dir.
    nested_attempts = out_dir / "nested-attempts"
    nested_attempts.mkdir(parents=True)
    sentinel = nested_attempts / "keep.txt"
    sentinel.write_text("alive", encoding="utf-8")
    with pytest.raises(GroupManifestError, match="distinct and non-nested"):
        select_highest_attempt_group_manifests(
            nested_attempts, out_dir, commit="sha230"
        )
    assert sentinel.read_text("utf-8") == "alive"
    sentinel.unlink()
    nested_attempts.rmdir()

    # E2 Primary: decision-factors failed in attempt 1 (debug artifact) and passed
    # in attempt 2; remaining 3 groups passed in attempt 1.
    df_debug_a1 = attempts_dir / "system-e2e-manifest-debug-decision-factors-51700-a1"
    df_debug_a1.mkdir()
    (df_debug_a1 / "failed-attempt-decision-factors-a1.txt").write_text(
        "failed\n", encoding="utf-8"
    )
    for grp in SYSTEM_E2E_GROUPS:
        if grp.name == "decision-factors":
            _stage_group(grp, 2, status="passed")
        else:
            _stage_group(grp, 1, status="passed")

    capsys.readouterr()
    rc = main(
        [
            "verify",
            "--attempts-dir",
            str(attempts_dir),
            "--dir",
            str(out_dir),
            "--commit",
            "sha230",
            "--max-attempt",
            "2",
        ]
    )
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["selected_attempts"] == {
        "decision-factors": 2,
        "markets-perf": 1,
        "primary": 1,
        "visual-backtest": 1,
    }

    mp_grp = GROUPS_BY_NAME["markets-perf"]

    # 1. Realistic CI failed debug artifact at a2 blocks fallback to passing a1.
    mp_debug_a2 = attempts_dir / "system-e2e-manifest-debug-markets-perf-51700-a2"
    mp_debug_a2.mkdir()
    (mp_debug_a2 / "failed-attempt-markets-perf-a2.txt").write_text(
        "failed\n", encoding="utf-8"
    )
    with pytest.raises(GroupManifestError, match=r"highest attempt 2.*failed"):
        select_highest_attempt_group_manifests(
            attempts_dir, out_dir, commit="sha230", max_attempt=2
        )
    for child in mp_debug_a2.iterdir():
        child.unlink()
    mp_debug_a2.rmdir()

    # 2. Gate directory at a2 with status="failed" blocks fallback to a1.
    gdir_a2 = _stage_group(mp_grp, 2, status="failed", failed=["today-markets-v2"])
    with pytest.raises(GroupManifestError, match="non-passing status"):
        select_highest_attempt_group_manifests(
            attempts_dir, out_dir, commit="sha230", max_attempt=2
        )

    # 3. Gate directory at a2 missing explicit "status" field blocks fallback to a1.
    _stage_group(mp_grp, 2, status=None)
    with pytest.raises(GroupManifestError, match="non-passing status None"):
        select_highest_attempt_group_manifests(
            attempts_dir, out_dir, commit="sha230", max_attempt=2
        )

    # 4. Gate directory at a2 with stale commit blocks fallback to a1.
    _stage_group(mp_grp, 2, status="passed", commit="wrong-sha")
    with pytest.raises(GroupManifestError, match="stale commit"):
        select_highest_attempt_group_manifests(
            attempts_dir, out_dir, commit="sha230", max_attempt=2
        )

    # 5. Gate directory at a2 missing manifest file blocks fallback to a1.
    (gdir_a2 / "manifest-markets-perf.json").unlink()
    with pytest.raises(GroupManifestError, match="must contain solely regular file"):
        select_highest_attempt_group_manifests(
            attempts_dir, out_dir, commit="sha230", max_attempt=2
        )
