"""Tests for system-E2E lane groups and fail-closed CI manifest verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tooling.ci.system_e2e_groups import (
    SCHEMA,
    SYSTEM_E2E_GROUPS,
    GroupManifestError,
    LaneGroup,
    main,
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
