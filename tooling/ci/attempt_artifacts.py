"""
Shared cross-attempt CI artifact staging and run-attempt parsing (Python 3.9+ stdlib).

Used by ``tooling.ci.system_e2e_groups`` (host Python in ``system-e2e-verify``),
``tooling.quality.test_shards``, and ``tooling.dev.system_tests``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple


class SelectedAttemptDir(NamedTuple):
    """Highest validated gate attempt directory selected for one shard or group ID."""

    item_id: str
    attempt: int
    directory: Path


def resolve_run_attempt(
    explicit: int | None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Resolve positive integer ``run_attempt`` from CLI or ``GITHUB_RUN_ATTEMPT``."""
    src_env = os.environ if env is None else env
    raw_env = src_env.get("GITHUB_RUN_ATTEMPT", "").strip()
    if explicit is not None:
        if isinstance(explicit, bool) or explicit < 1:
            raise ValueError(f"--run-attempt must be >= 1 (got {explicit!r})")
        return explicit
    if raw_env:
        if not raw_env.isdigit() or int(raw_env) < 1:
            raise ValueError(f"invalid GITHUB_RUN_ATTEMPT: {raw_env!r}")
        return int(raw_env)
    return 1


def _is_subpath(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def ensure_disjoint_directories(
    paths: Sequence[Path],
    error_cls: type[ValueError] = ValueError,
) -> list[Path]:
    """Reject symlinked directories and symmetric pairwise nesting."""
    for p in paths:
        if p.is_symlink():
            raise error_cls(f"directory path must not be a symlink: {p}")
    resolved = [p.resolve() for p in paths]
    for i, left in enumerate(resolved):
        for right in resolved[i + 1 :]:
            if left == right or _is_subpath(left, right) or _is_subpath(right, left):
                raise error_cls(
                    "attempt and output directories must be distinct and non-nested: "
                    f"{left} vs {right}"
                )
    return resolved


def _parse_one_attempt_entry(
    entry: Path,
    pattern: re.Pattern[str],
    valid_set: set[str],
    max_attempt: int | None,
    error_cls: type[ValueError],
) -> tuple[str, str, int, str]:
    if entry.is_symlink() or not entry.is_dir():
        raise error_cls(
            f"unexpected non-directory or symlink in attempts_dir: {entry.name}"
        )
    m = pattern.fullmatch(entry.name)
    if m is None:
        raise error_cls(f"unrecognized attempt artifact directory: {entry.name}")
    kind = "debug" if m.group("debug") else "gate"
    item_id = m.group("item_id")
    run_id = m.group("run_id")
    attempt = int(m.group("attempt"))
    if item_id not in valid_set:
        raise error_cls(f"unknown or out-of-range item {item_id!r} in {entry.name}")
    if attempt < 1 or (max_attempt is not None and attempt > max_attempt):
        raise error_cls(f"invalid run_attempt {attempt} in {entry.name}")
    return item_id, run_id, attempt, kind


def collect_attempt_directories(
    attempts_dir: Path,
    *,
    prefix: str,
    expected_ids: Sequence[str],
    max_attempt: int | None = None,
    error_cls: type[ValueError] = ValueError,
) -> list[SelectedAttemptDir]:
    """
    Pick strictly the highest ``run_attempt`` directory for every ``item_id``.

    Matches both ``<prefix>-<id>-<run_id>-a<attempt>`` (gate) and
    ``<prefix>-debug-<id>-<run_id>-a<attempt>`` (failed debug). If the highest
    observed attempt for any ``item_id`` is a ``debug`` artifact, raises
    ``error_cls`` immediately without falling back to an older passing attempt.
    """
    if max_attempt is not None and (isinstance(max_attempt, bool) or max_attempt < 1):
        raise error_cls(f"invalid max_attempt: {max_attempt}")
    if attempts_dir.is_symlink() or not attempts_dir.is_dir():
        raise error_cls(f"attempts directory does not exist: {attempts_dir}")
    pattern = re.compile(
        rf"^{re.escape(prefix)}-(?P<debug>debug-)?(?P<item_id>.+)-(?P<run_id>\d+)-a(?P<attempt>\d+)$"
    )
    valid_set = set(expected_ids)
    by_id: dict[str, dict[int, tuple[str, Path]]] = {}
    expected_run_id: str | None = None
    for entry in sorted(attempts_dir.iterdir(), key=lambda p: p.name):
        item_id, run_id, attempt, kind = _parse_one_attempt_entry(
            entry, pattern, valid_set, max_attempt, error_cls
        )
        if expected_run_id is None:
            expected_run_id = run_id
        elif run_id != expected_run_id:
            raise error_cls(
                f"mixed workflow run_ids in attempts_dir: {expected_run_id} vs {run_id}"
            )
        bucket = by_id.setdefault(item_id, {})
        if attempt in bucket:
            raise error_cls(f"duplicate attempt {attempt} for {item_id!r}")
        bucket[attempt] = (kind, entry)

    selected: list[SelectedAttemptDir] = []
    for item_id in expected_ids:
        bucket = by_id.get(item_id)
        if not bucket:
            raise error_cls(f"missing {item_id!r} in attempts_dir")
        best_attempt = max(bucket)
        kind, best_dir = bucket[best_attempt]
        if kind != "gate":
            raise error_cls(
                f"highest attempt {best_attempt} for {item_id!r} failed "
                f"({best_dir.name}); refusing fallback to older attempt"
            )
        selected.append(SelectedAttemptDir(item_id, best_attempt, best_dir))
    return selected
