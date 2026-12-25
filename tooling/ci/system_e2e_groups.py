"""
Authoritative system-E2E lane groups and fail-closed CI manifest verification.

Pure Python 3.9+ stdlib so this module runs directly in GitHub Actions host
Python (``system-e2e-verify``) as well as inside ``tooling.dev.system_tests``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from tooling.ci.attempt_artifacts import (
    collect_attempt_directories,
    ensure_disjoint_directories,
)

SCHEMA = "ditto.system-e2e-group.v1"


class LaneGroup(NamedTuple):
    """Named CI runner group over isolated system-E2E lanes."""

    name: str
    lanes: tuple[str, ...]
    workers: int


# Authoritative 4-group partition across all 9 isolated system-E2E lanes:
# - `primary` keeps isolated Vite preview + backend restart/outage/blackhole.
# - `markets-perf` runs serially (`workers=1`) so the 5,000-stock 33ms heatmap
#   frame assertion runs without sibling browser/backend CPU contention.
SYSTEM_E2E_GROUPS: tuple[LaneGroup, ...] = (
    LaneGroup("primary", ("primary",), 1),
    LaneGroup("decision-factors", ("n3-v15-decision-workbench", "factor-charts"), 2),
    LaneGroup(
        "visual-backtest",
        ("v15-visual-craft", "n4-sota-quant-workbench", "backtest-research-loop"),
        2,
    ),
    LaneGroup(
        "markets-perf",
        ("today-markets-v2", "phase3-closed-loop", "watchlist-instrument-chart"),
        1,
    ),
)
GROUPS_BY_NAME: dict[str, LaneGroup] = {g.name: g for g in SYSTEM_E2E_GROUPS}


class GroupManifestError(ValueError):
    """System-E2E group manifest evidence is missing, stale, duplicated, or failed."""


def validate_system_e2e_groups(
    expected_lanes: set[str],
    groups: Sequence[LaneGroup] = SYSTEM_E2E_GROUPS,
) -> None:
    """Verify ``groups`` partition ``expected_lanes`` once with required isolation."""
    seen_names: set[str] = set()
    seen_lanes: list[str] = []
    for group in groups:
        if not group.name.strip():
            raise ValueError("system-E2E group name must be non-empty")
        if group.name in seen_names:
            raise ValueError(f"duplicate system-E2E group name: '{group.name}'")
        seen_names.add(group.name)
        if group.workers < 1:
            raise ValueError(f"group '{group.name}' must have workers >= 1")
        if not group.lanes:
            raise ValueError(f"group '{group.name}' has no lanes")
        if "today-markets-v2" in group.lanes and group.workers != 1:
            raise ValueError("today-markets-v2 must run in a serial (workers=1) group")
        if "primary" in group.lanes and (group.workers != 1 or len(group.lanes) != 1):
            raise ValueError(
                "primary lane must run isolated in its own workers=1 group"
            )
        seen_lanes.extend(group.lanes)
    dups = sorted({ln for ln in seen_lanes if seen_lanes.count(ln) > 1})
    if dups:
        raise ValueError(f"duplicate lanes across SYSTEM_E2E_GROUPS: {dups}")
    missing = sorted(expected_lanes - set(seen_lanes))
    extra = sorted(set(seen_lanes) - expected_lanes)
    if missing or extra:
        raise ValueError(
            f"SYSTEM_E2E_GROUPS coverage drift: missing={missing}, extra={extra}"
        )


def _read_manifest_dict(path: Path) -> dict[str, object]:
    if path.is_symlink() or not path.is_file():
        raise GroupManifestError(f"manifest is not a regular file: {path.name}")
    try:
        raw = json.loads(path.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
        raise GroupManifestError(f"unreadable manifest {path.name}: {err}") from err
    if not isinstance(raw, dict):
        raise GroupManifestError(f"manifest must be a JSON object: {path.name}")
    return raw


def _verify_group_manifest_header(
    raw: dict[str, object],
    name: str,
    expected_group: LaneGroup,
    commit: str,
    expected_attempt: int | None,
) -> None:
    if raw.get("schema") != SCHEMA:
        raise GroupManifestError(f"invalid schema in {name}")
    if raw.get("commit") != commit:
        raise GroupManifestError(f"stale commit in {name}")
    if raw.get("group") != expected_group.name:
        raise GroupManifestError(
            f"group mismatch in {name}: expected {expected_group.name!r}"
        )
    status = (
        raw.get("status")
        if expected_attempt is not None
        else raw.get("status", "passed")
    )
    if status != "passed":
        raise GroupManifestError(f"non-passing status {status!r} in {name}")
    ra = (
        raw.get("run_attempt")
        if expected_attempt is not None
        else raw.get("run_attempt", 1)
    )
    if not isinstance(ra, int) or isinstance(ra, bool) or ra < 1:
        raise GroupManifestError(f"invalid run_attempt in {name}")
    if expected_attempt is not None and ra != expected_attempt:
        raise GroupManifestError(
            f"run_attempt mismatch in {name}: got {ra!r}, expected {expected_attempt}"
        )


def _verify_one_group_manifest(
    path: Path,
    expected_group: LaneGroup,
    commit: str,
    *,
    expected_attempt: int | None = None,
) -> list[str]:
    raw = _read_manifest_dict(path)
    _verify_group_manifest_header(
        raw, path.name, expected_group, commit, expected_attempt
    )
    failed = raw.get("failed")
    passed = raw.get("passed")
    lanes = raw.get("lanes")
    workers = raw.get("workers")
    if (
        not isinstance(failed, list)
        or failed
        or not isinstance(passed, list)
        or not isinstance(lanes, list)
        or any(not isinstance(x, str) for x in passed)
        or any(not isinstance(x, str) for x in lanes)
    ):
        raise GroupManifestError(f"failed or malformed lanes in {path.name}")
    if not isinstance(workers, int) or isinstance(workers, bool) or workers < 1:
        raise GroupManifestError(f"invalid workers count in {path.name}")
    if expected_group.workers == 1 and workers != 1:
        raise GroupManifestError(
            f"isolated group {expected_group.name!r} ran with workers={workers}"
        )
    exp = list(expected_group.lanes)
    if len(passed) != len(set(passed)) or set(passed) != set(exp):
        raise GroupManifestError(
            f"passed lanes mismatch in {path.name}: "
            f"got {sorted(passed)}, expected {sorted(exp)}"
        )
    if set(lanes) != set(exp):
        raise GroupManifestError(
            f"executed lanes mismatch in {path.name}: "
            f"got {sorted(lanes)}, expected {sorted(exp)}"
        )
    return list(passed)


def verify_group_manifests(
    directory: Path,
    *,
    commit: str,
    groups: Sequence[LaneGroup] = SYSTEM_E2E_GROUPS,
) -> dict[str, object]:
    """Fail closed unless every CI E2E group manifest exists and proves all 9 lanes."""
    expected_commit = commit.strip()
    if not expected_commit:
        raise GroupManifestError("commit SHA must be non-empty")
    if directory.is_symlink() or not directory.is_dir():
        raise GroupManifestError(f"manifest directory does not exist: {directory}")
    expected_by_file = {f"manifest-{g.name}.json": g for g in groups}
    actual_entries = sorted(p.name for p in directory.iterdir())
    if set(actual_entries) != set(expected_by_file):
        raise GroupManifestError(
            f"manifest file set mismatch: expected {sorted(expected_by_file)}, "
            f"found {actual_entries}"
        )
    all_passed: list[str] = []
    for filename, group in sorted(expected_by_file.items()):
        all_passed.extend(
            _verify_one_group_manifest(directory / filename, group, expected_commit)
        )
    expected_all_lanes = [ln for g in groups for ln in g.lanes]
    if len(all_passed) != len(set(all_passed)) or set(all_passed) != set(
        expected_all_lanes
    ):
        raise GroupManifestError(
            "aggregate system-E2E lane coverage mismatch across groups"
        )
    return {
        "groups": len(groups),
        "lanes": len(all_passed),
        "commit": expected_commit,
    }


def select_highest_attempt_group_manifests(
    attempts_dir: Path,
    output_dir: Path,
    *,
    commit: str,
    groups: Sequence[LaneGroup] = SYSTEM_E2E_GROUPS,
    max_attempt: int | None = None,
) -> dict[str, int]:
    """Select strictly the highest ``run_attempt`` per E2E group and verify."""
    expected_commit = commit.strip()
    if not expected_commit:
        raise GroupManifestError("commit SHA must be non-empty")
    _, res_out = ensure_disjoint_directories(
        (attempts_dir, output_dir), GroupManifestError
    )
    group_map = {g.name: g for g in groups}
    selected_dirs = collect_attempt_directories(
        attempts_dir,
        prefix="system-e2e-manifest",
        expected_ids=[g.name for g in groups],
        max_attempt=max_attempt,
        error_cls=GroupManifestError,
    )
    selected: list[tuple[str, int, Path]] = []
    for item in selected_dirs:
        group = group_map[item.item_id]
        expected_file = f"manifest-{group.name}.json"
        children = sorted(item.directory.iterdir(), key=lambda p: p.name)
        if (
            len(children) != 1
            or children[0].name != expected_file
            or children[0].is_symlink()
            or not children[0].is_file()
        ):
            found = [c.name for c in children]
            raise GroupManifestError(
                f"attempt {item.directory.name} must contain solely regular file "
                f"{expected_file} (found {found})"
            )
        _verify_one_group_manifest(
            children[0],
            group,
            expected_commit,
            expected_attempt=item.attempt,
        )
        selected.append((group.name, item.attempt, children[0]))

    shutil.rmtree(res_out, ignore_errors=True)
    res_out.mkdir(parents=True, exist_ok=True)
    chosen: dict[str, int] = {}
    for gname, best_attempt, src in selected:
        shutil.copy2(src, res_out / f"manifest-{gname}.json")
        chosen[gname] = best_attempt
    verify_group_manifests(res_out, commit=expected_commit, groups=groups)
    return chosen


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for Deep CI ``system-e2e-verify`` job."""
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    ver = sub.add_parser("verify")
    ver.add_argument("--dir", type=Path, required=True)
    ver.add_argument("--attempts-dir", type=Path, default=None)
    ver.add_argument("--commit", required=True)
    ver.add_argument("--max-attempt", type=int, default=None)
    args = p.parse_args(argv)
    try:
        selected_attempts: dict[str, int] | None = None
        if args.attempts_dir is not None:
            selected_attempts = select_highest_attempt_group_manifests(
                args.attempts_dir,
                args.dir,
                commit=args.commit,
                max_attempt=args.max_attempt,
            )
        res = verify_group_manifests(args.dir, commit=args.commit)
        if selected_attempts is not None:
            res["selected_attempts"] = selected_attempts
    except GroupManifestError as err:
        sys.stderr.write(f"system-e2e manifest verification failed: {err}\n")
        return 1
    sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
