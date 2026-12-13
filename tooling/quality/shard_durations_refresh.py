"""
Weekly shard_durations.json drift detection and refresh artifact generator.

Collects ``junit-*.xml`` evidence from recent successful ``main`` CI runs (or
recently merged PR ``ci.yml`` runs when ``main`` took the ``MAIN_EVIDENCE``
fast path), delegates manifest recalculation to
:func:`tooling.quality.test_shards.refresh_durations`, and writes an auditable
candidate manifest, unified diff patch, JSON drift report, and Markdown PR
recommendation without mutating repository state.
"""

from __future__ import annotations

import argparse
import difflib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from tooling.quality.test_shards import (
    ShardError,
    read_duration_manifest,
    refresh_durations,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_MANIFEST = Path(__file__).with_name("shard_durations.json")
_JUNIT_FILENAME_RE = re.compile(r"^junit-[A-Za-z0-9_.-]+\.xml$")
_SHARD_ARTIFACT_RE = re.compile(r"^backend-shard-(\d+)-(\d+)$")
_MAIN_QUALIFYING_EVENTS = frozenset({"push", "workflow_dispatch", "schedule"})
_ZIP_CHUNK_BYTES = 64 * 1024
_MAX_MEMBER_BYTES = 32 * 1024 * 1024
_MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
_DEFAULT_DRIFT_THRESHOLD = 0.20
_DEFAULT_COUNT_THRESHOLD = 10
_DEFAULT_MIN_FILE_SECONDS = 2.0
_SIGNIFICANT_DRIFT_FILE_COUNT = 5
_TOP_DRIFT_LIMIT = 10

RefreshStatus = Literal["refreshed", "no_source_run"]


class ShardRefreshError(RuntimeError):
    """Raised when GitHub evidence retrieval or manifest refresh fails."""


@dataclass(frozen=True, slots=True)
class CollectedSource:
    """Provenance of downloaded CI JUnit shard artifacts."""

    run_id: int
    head_sha: str
    origin: str
    shard_count: int
    junit_files: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class FileDurationDrift:
    """Per-file duration delta between checked-in and refreshed manifests."""

    file: str
    old_seconds: float
    new_seconds: float
    delta_seconds: float
    relative_drift: float


@dataclass(frozen=True, slots=True)
class DriftReport:
    """Structured comparison between checked-in and refreshed shard durations."""

    old_file_count: int
    new_file_count: int
    added_files: tuple[str, ...]
    removed_files: tuple[str, ...]
    total_seconds_old: float
    total_seconds_new: float
    total_relative_drift: float
    max_file_relative_drift: float
    significant_drifted_count: int
    drift_threshold: float
    count_threshold: int
    drift_exceeded: bool
    drift_reasons: tuple[str, ...]
    top_drifted_files: tuple[FileDurationDrift, ...]


@dataclass(frozen=True, slots=True)
class RefreshConfig:
    """Parameters for a read-only shard durations refresh run."""

    repo_root: Path
    manifest_path: Path
    output_dir: Path
    junit_globs: tuple[str, ...] = ()
    from_github: bool = False
    repo: str = ""
    shard_count: int = 6
    run_id: int | None = None
    drift_threshold: float = _DEFAULT_DRIFT_THRESHOLD
    count_threshold: int = _DEFAULT_COUNT_THRESHOLD


@dataclass(frozen=True, slots=True)
class RefreshOutcome:
    """Result returned by :func:`run_refresh`."""

    status: RefreshStatus
    source: CollectedSource | None
    report: DriftReport | None
    output_dir: Path


@dataclass(frozen=True, slots=True)
class _ShardRunCandidate:
    """Candidate CI workflow run exposing a complete shard artifact set."""

    run_id: int
    head_sha: str
    origin: str
    created_at: str
    artifacts: Mapping[int, int]


def _validate_positive_int(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ShardRefreshError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _validate_non_negative_int(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ShardRefreshError(f"{name} must be an integer >= 0, got {value!r}")
    return value


def _validate_positive_finite_float(name: str, value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value <= 0.0
    ):
        raise ShardRefreshError(f"{name} must be a finite number > 0, got {value!r}")
    return float(value)


def _validate_duration_mapping(
    label: str, durations: Mapping[str, float]
) -> dict[str, float]:
    validated: dict[str, float] = {}
    for name, seconds in durations.items():
        if (
            not isinstance(name, str)
            or isinstance(seconds, bool)
            or not isinstance(seconds, int | float)
            or not math.isfinite(seconds)
            or seconds < 0.0
        ):
            raise ShardRefreshError(
                f"{label} contains invalid duration for {name!r}: {seconds!r}"
            )
        validated[name] = float(seconds)
    return validated


def _iso_timestamp(raw: object) -> float:
    if not isinstance(raw, str) or not raw:
        return 0.0
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError:
        return 0.0


def _freshness_key(created_at: str, run_id: int) -> tuple[float, int]:
    return (_iso_timestamp(created_at), run_id)


def _gh_api(endpoint: str, *, timeout: int) -> bytes:
    """Invoke resolved ``gh api`` and return raw stdout bytes."""
    gh_bin = shutil.which("gh")
    if gh_bin is None:
        raise ShardRefreshError("gh executable not found in PATH")
    try:
        proc = subprocess.run(  # noqa: S603 - resolved gh binary and GitHub REST route
            [gh_bin, "api", endpoint],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as error:
        raise ShardRefreshError(f"gh api failed: {error}") from error
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()[:400]
        raise ShardRefreshError(
            f"gh api {endpoint} failed ({proc.returncode}): {stderr}"
        )
    return proc.stdout


def _gh_json(endpoint: str) -> object:
    """Invoke ``gh api`` for a JSON endpoint."""
    raw = _gh_api(endpoint, timeout=60)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ShardRefreshError(f"malformed JSON from {endpoint}: {error}") from error


def _gh_bytes(endpoint: str) -> bytes:
    """Invoke ``gh api`` for a binary endpoint such as an artifact zip."""
    return _gh_api(endpoint, timeout=120)


def _read_zip_member_bounded(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    remaining_archive_bytes: int,
) -> bytes:
    """Stream-read a zip member while enforcing caps on actual decompressed bytes."""
    if info.file_size > _MAX_MEMBER_BYTES:
        raise ShardRefreshError(f"artifact member exceeds size cap: {info.filename}")
    if info.file_size > remaining_archive_bytes:
        raise ShardRefreshError("artifact archive exceeds size cap")
    chunks: list[bytes] = []
    member_bytes = 0
    with archive.open(info, "r") as stream:
        while True:
            chunk = stream.read(_ZIP_CHUNK_BYTES)
            if not chunk:
                break
            member_bytes += len(chunk)
            if member_bytes > _MAX_MEMBER_BYTES:
                raise ShardRefreshError(
                    f"artifact member exceeds size cap: {info.filename}"
                )
            if member_bytes > remaining_archive_bytes:
                raise ShardRefreshError("artifact archive exceeds size cap")
            chunks.append(chunk)
    return b"".join(chunks)


def _extract_single_manifest_bytes(archive_bytes: bytes, expected_name: str) -> bytes:
    """Locate and bounded-read the unique shard manifest JSON inside one zip."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            matches = [
                info
                for info in archive.infolist()
                if not info.is_dir()
                and not PurePosixPath(info.filename).is_absolute()
                and ".." not in PurePosixPath(info.filename).parts
                and PurePosixPath(info.filename).name == expected_name
            ]
            if len(matches) != 1:
                raise ShardRefreshError(
                    f"shard artifact must contain exactly one {expected_name}, "
                    + f"found {len(matches)}"
                )
            return _read_zip_member_bounded(
                archive,
                matches[0],
                remaining_archive_bytes=_MAX_ARCHIVE_BYTES,
            )
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as error:
        if isinstance(error, ShardRefreshError):
            raise
        raise ShardRefreshError(f"invalid artifact zip: {error}") from error


def verify_shard_manifest(
    archive_bytes: bytes, *, shard_index: int, shard_count: int
) -> str:
    """
    Validate ``shard-{shard_index}.json`` inside one shard artifact zip.

    Returns the verified non-empty commit SHA recorded by the shard manifest.
    """
    _validate_non_negative_int("shard_index", shard_index)
    _validate_positive_int("shard_count", shard_count)
    if shard_index >= shard_count:
        raise ShardRefreshError(
            f"shard_index {shard_index} must be < shard_count {shard_count}"
        )
    expected_name = f"shard-{shard_index}.json"
    raw = _extract_single_manifest_bytes(archive_bytes, expected_name)
    try:
        report = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ShardRefreshError(
            f"malformed {expected_name} in shard {shard_index}: {error}"
        ) from error

    if not isinstance(report, dict):
        raise ShardRefreshError(f"{expected_name} must be a JSON object")
    status = report.get("status")
    index = report.get("index")
    count = report.get("count")
    commit = report.get("commit")
    if (
        status != "passed"
        or type(index) is not int
        or index != shard_index
        or type(count) is not int
        or count != shard_count
        or not isinstance(commit, str)
        or not commit
    ):
        raise ShardRefreshError(
            f"shard {shard_index} manifest failed validation "
            + f"(status={status!r}, index={index!r}, count={count!r})"
        )
    return commit


def extract_junit_files(
    archive_bytes: bytes, dest_dir: Path, *, shard_index: int
) -> list[Path]:
    """Safely extract ``junit-*.xml`` files from one shard artifact zip."""
    _validate_non_negative_int("shard_index", shard_index)
    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    seen_basenames: dict[str, int] = {}
    total_bytes = 0
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                member = PurePosixPath(info.filename)
                if member.is_absolute() or ".." in member.parts:
                    continue
                basename = member.name
                if not _JUNIT_FILENAME_RE.fullmatch(basename):
                    continue
                data = _read_zip_member_bounded(
                    archive,
                    info,
                    remaining_archive_bytes=_MAX_ARCHIVE_BYTES - total_bytes,
                )
                total_bytes += len(data)
                occurrence = seen_basenames.get(basename, 0)
                seen_basenames[basename] = occurrence + 1
                filename = (
                    f"shard{shard_index}-{basename}"
                    if occurrence == 0
                    else f"shard{shard_index}-dup{occurrence}-{basename}"
                )
                target = dest_dir / filename
                target.write_bytes(data)
                extracted.append(target)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as error:
        if isinstance(error, ShardRefreshError):
            raise
        raise ShardRefreshError(f"invalid artifact zip: {error}") from error
    return sorted(extracted)


def _parse_shard_artifact_entry(
    item: object, *, run_id: int
) -> tuple[int, int | None] | None:
    """Return ``(shard_index, active_artifact_id_or_none)`` for matching shard items."""
    if not isinstance(item, dict):
        return None
    name = item.get("name")
    if not isinstance(name, str):
        return None
    match = _SHARD_ARTIFACT_RE.fullmatch(name)
    if not match or int(match.group(2)) != run_id:
        return None
    index = int(match.group(1))
    if item.get("expired") is True:
        return index, None
    artifact_id = item.get("id")
    if type(artifact_id) is not int or artifact_id < 1:
        return index, None
    return index, artifact_id


def _complete_shard_artifacts(
    repo: str, run_id: int, shard_count: int
) -> dict[int, int] | None:
    """
    Return ``{shard_index: newest_artifact_id}`` iff exactly ``0..shard_count-1`` exist.

    Rejects runs exposing shards with ``index >= shard_count`` (even if expired,
    e.g., a legacy 10-shard topology when 6 shards are expected) and preserves
    the highest ``artifact_id`` per shard index across workflow rerun attempts.
    """
    _validate_positive_int("run_id", run_id)
    _validate_positive_int("shard_count", shard_count)
    payload = _gh_json(f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100")
    if not isinstance(payload, dict):
        return None
    raw_artifacts = payload.get("artifacts")
    if not isinstance(raw_artifacts, list):
        return None
    found: dict[int, int] = {}
    for item in raw_artifacts:
        parsed = _parse_shard_artifact_entry(item, run_id=run_id)
        if parsed is None:
            continue
        index, artifact_id = parsed
        if index >= shard_count:
            return None
        if artifact_id is None:
            continue
        previous = found.get(index)
        if previous is None or artifact_id > previous:
            found[index] = artifact_id
    if set(found) != set(range(shard_count)):
        return None
    return found


def _download_shards(
    repo: str,
    *,
    run_id: int,
    head_sha: str,
    origin: str,
    artifacts: Mapping[int, int],
    dest_dir: Path,
) -> CollectedSource:
    shard_count = len(artifacts)
    junit_files: list[Path] = []
    manifest_commits: set[str] = set()
    for shard_index in sorted(artifacts):
        artifact_id = artifacts[shard_index]
        blob = _gh_bytes(f"repos/{repo}/actions/artifacts/{artifact_id}/zip")
        manifest_commits.add(
            verify_shard_manifest(
                blob, shard_index=shard_index, shard_count=shard_count
            )
        )
        junit_files.extend(extract_junit_files(blob, dest_dir, shard_index=shard_index))
    if len(manifest_commits) != 1:
        raise ShardRefreshError(
            f"run {run_id} shard manifests disagree on commit SHA: "
            + f"{sorted(manifest_commits)}"
        )
    if not junit_files:
        raise ShardRefreshError(
            f"run {run_id} shard artifacts contained zero junit-*.xml files"
        )
    return CollectedSource(
        run_id=run_id,
        head_sha=head_sha,
        origin=origin,
        shard_count=shard_count,
        junit_files=tuple(sorted(junit_files)),
    )


def _is_qualifying_main_run(run: object, *, repo: str) -> bool:
    if not isinstance(run, dict):
        return False
    run_id = run.get("id")
    head_sha = run.get("head_sha")
    event = run.get("event")
    if (
        isinstance(run_id, bool)
        or not isinstance(run_id, int)
        or run_id < 1
        or not isinstance(head_sha, str)
        or not head_sha
        or event not in _MAIN_QUALIFYING_EVENTS
    ):
        return False
    head_branch = run.get("head_branch")
    if head_branch is not None and head_branch != "main":
        return False
    conclusion = run.get("conclusion")
    if conclusion is not None and conclusion != "success":
        return False
    head_repo = run.get("head_repository")
    if isinstance(head_repo, dict):
        full_name = head_repo.get("full_name")
        if full_name is not None and (
            not isinstance(full_name, str) or full_name.casefold() != repo.casefold()
        ):
            return False
    return True


def _find_main_run_with_shards(
    repo: str, shard_count: int
) -> _ShardRunCandidate | None:
    """Return the freshest genuine ``main`` CI run with a complete shard set."""
    runs_payload = _gh_json(
        f"repos/{repo}/actions/workflows/ci.yml/runs"
        + "?branch=main&status=success&per_page=30"
    )
    if not isinstance(runs_payload, dict):
        return None
    workflow_runs = runs_payload.get("workflow_runs")
    if not isinstance(workflow_runs, list):
        return None

    qualifying = [
        run for run in workflow_runs if _is_qualifying_main_run(run, repo=repo)
    ]
    qualifying.sort(
        key=lambda run: _freshness_key(
            str(run.get("created_at") or ""),
            int(run["id"]),
        ),
        reverse=True,
    )
    for run in qualifying:
        run_id = int(run["id"])
        artifacts = _complete_shard_artifacts(repo, run_id, shard_count)
        if artifacts is not None:
            return _ShardRunCandidate(
                run_id=run_id,
                head_sha=str(run["head_sha"]),
                origin=f"main-{run['event']}",
                created_at=str(run.get("created_at") or ""),
                artifacts=artifacts,
            )
    return None


def _find_merged_pr_run_with_shards(
    repo: str, shard_count: int
) -> _ShardRunCandidate | None:
    pulls_payload = _gh_json(
        f"repos/{repo}/pulls?state=closed&base=main&sort=updated&direction=desc"
        + "&per_page=20"
    )
    if not isinstance(pulls_payload, list):
        return None
    merged_pulls = [
        pull
        for pull in pulls_payload
        if isinstance(pull, dict)
        and isinstance(pull.get("merged_at"), str)
        and bool(pull.get("merged_at"))
        and isinstance(pull.get("merge_commit_sha"), str)
        and bool(pull.get("merge_commit_sha"))
        and not isinstance(pull.get("number"), bool)
        and isinstance(pull.get("number"), int)
    ]
    merged_pulls.sort(
        key=lambda pull: (_iso_timestamp(pull["merged_at"]), int(pull["number"])),
        reverse=True,
    )
    for pull in merged_pulls:
        head = pull.get("head")
        if not isinstance(head, dict):
            continue
        head_sha = head.get("sha")
        if not isinstance(head_sha, str) or not head_sha:
            continue
        pr_runs = _gh_json(
            f"repos/{repo}/actions/workflows/ci.yml/runs"
            + f"?head_sha={head_sha}&event=pull_request&status=success&per_page=10"
        )
        if not isinstance(pr_runs, dict):
            continue
        workflow_runs = pr_runs.get("workflow_runs")
        if not isinstance(workflow_runs, list):
            continue
        valid_runs = [
            run
            for run in workflow_runs
            if isinstance(run, dict)
            and not isinstance(run.get("id"), bool)
            and isinstance(run.get("id"), int)
            and run["id"] >= 1
            and run.get("event", "pull_request") == "pull_request"
            and (run.get("conclusion") is None or run.get("conclusion") == "success")
        ]
        valid_runs.sort(
            key=lambda run: _freshness_key(
                str(run.get("created_at") or ""),
                int(run["id"]),
            ),
            reverse=True,
        )
        for run in valid_runs:
            run_id = int(run["id"])
            artifacts = _complete_shard_artifacts(repo, run_id, shard_count)
            if artifacts is not None:
                return _ShardRunCandidate(
                    run_id=run_id,
                    head_sha=head_sha,
                    origin=f"merged-pr#{pull['number']}",
                    created_at=str(run.get("created_at") or ""),
                    artifacts=artifacts,
                )
    return None


def _select_freshest_candidate(
    main_candidate: _ShardRunCandidate | None,
    pr_candidate: _ShardRunCandidate | None,
) -> _ShardRunCandidate | None:
    if main_candidate is None:
        return pr_candidate
    if pr_candidate is None:
        return main_candidate
    main_key = _freshness_key(main_candidate.created_at, main_candidate.run_id)
    pr_key = _freshness_key(pr_candidate.created_at, pr_candidate.run_id)
    return pr_candidate if pr_key > main_key else main_candidate


def collect_junit_from_github(
    *,
    repo: str,
    shard_count: int,
    dest_dir: Path,
    run_id: int | None = None,
) -> CollectedSource | None:
    """Download a complete set of verified shard JUnit XML files from GitHub Actions."""
    _validate_positive_int("shard_count", shard_count)
    if run_id is not None:
        _validate_positive_int("run_id", run_id)
        run_info = _gh_json(f"repos/{repo}/actions/runs/{run_id}")
        if not isinstance(run_info, dict):
            raise ShardRefreshError(f"unexpected metadata payload for run {run_id}")
        status = run_info.get("status")
        conclusion = run_info.get("conclusion")
        if status != "completed" or conclusion != "success":
            raise ShardRefreshError(
                f"run {run_id} is not a completed successful run "
                + f"(status={status!r}, conclusion={conclusion!r})"
            )
        head_sha = str(run_info.get("head_sha") or "")
        artifacts = _complete_shard_artifacts(repo, run_id, shard_count)
        if artifacts is None:
            raise ShardRefreshError(
                f"run {run_id} does not expose an exact "
                + f"{shard_count}-shard artifact set"
            )
        return _download_shards(
            repo,
            run_id=run_id,
            head_sha=head_sha,
            origin="workflow-dispatch-run-id",
            artifacts=artifacts,
            dest_dir=dest_dir,
        )

    main_candidate = _find_main_run_with_shards(repo, shard_count)
    pr_candidate = _find_merged_pr_run_with_shards(repo, shard_count)
    candidate = _select_freshest_candidate(main_candidate, pr_candidate)
    if candidate is None:
        return None
    return _download_shards(
        repo,
        run_id=candidate.run_id,
        head_sha=candidate.head_sha,
        origin=candidate.origin,
        artifacts=candidate.artifacts,
        dest_dir=dest_dir,
    )


def compute_drift_report(
    old_durations: Mapping[str, float],
    new_durations: Mapping[str, float],
    *,
    drift_threshold: float = _DEFAULT_DRIFT_THRESHOLD,
    count_threshold: int = _DEFAULT_COUNT_THRESHOLD,
    min_file_seconds: float = _DEFAULT_MIN_FILE_SECONDS,
) -> DriftReport:
    """Compare checked-in vs refreshed durations and flag actionable drift."""
    drift_threshold = _validate_positive_finite_float(
        "drift_threshold", drift_threshold
    )
    count_threshold = _validate_positive_int("count_threshold", count_threshold)
    min_file_seconds = _validate_positive_finite_float(
        "min_file_seconds", min_file_seconds
    )
    old_clean = _validate_duration_mapping("old_durations", old_durations)
    new_clean = _validate_duration_mapping("new_durations", new_durations)

    old_keys = set(old_clean)
    new_keys = set(new_clean)
    added = tuple(sorted(new_keys - old_keys))
    removed = tuple(sorted(old_keys - new_keys))

    total_old = round(sum(old_clean.values()), 3)
    total_new = round(sum(new_clean.values()), 3)
    total_rel = abs(total_new - total_old) / max(total_old, 1.0)

    drifted_rows: list[FileDurationDrift] = []
    max_file_rel = 0.0
    significant_count = 0
    for name in sorted(old_keys & new_keys):
        old_val = old_clean[name]
        new_val = new_clean[name]
        delta = round(new_val - old_val, 3)
        rel = abs(delta) / max(old_val, min_file_seconds)
        if max(old_val, new_val) >= min_file_seconds:
            max_file_rel = max(max_file_rel, rel)
            if abs(delta) >= min_file_seconds and rel >= drift_threshold:
                significant_count += 1
        if abs(delta) > 0.0:
            drifted_rows.append(
                FileDurationDrift(
                    file=name,
                    old_seconds=round(old_val, 3),
                    new_seconds=round(new_val, 3),
                    delta_seconds=delta,
                    relative_drift=round(rel, 4),
                )
            )
    drifted_rows.sort(key=lambda row: (-abs(row.delta_seconds), row.file))

    reasons: list[str] = []
    if len(added) >= count_threshold:
        reasons.append(
            f"{len(added)} new test files missing from manifest (>= {count_threshold})"
        )
    if len(removed) >= count_threshold:
        reasons.append(
            f"{len(removed)} deleted test files still in manifest "
            + f"(>= {count_threshold})"
        )
    if total_rel >= drift_threshold:
        reasons.append(
            f"total duration drifted {total_rel:.1%} (>= {drift_threshold:.0%})"
        )
    if significant_count >= _SIGNIFICANT_DRIFT_FILE_COUNT:
        reasons.append(
            f"{significant_count} test files drifted >= {drift_threshold:.0%} "
            + f"(>= {_SIGNIFICANT_DRIFT_FILE_COUNT} files)"
        )

    return DriftReport(
        old_file_count=len(old_clean),
        new_file_count=len(new_clean),
        added_files=added,
        removed_files=removed,
        total_seconds_old=total_old,
        total_seconds_new=total_new,
        total_relative_drift=round(total_rel, 4),
        max_file_relative_drift=round(max_file_rel, 4),
        significant_drifted_count=significant_count,
        drift_threshold=drift_threshold,
        count_threshold=count_threshold,
        drift_exceeded=bool(reasons),
        drift_reasons=tuple(reasons),
        top_drifted_files=tuple(drifted_rows[:_TOP_DRIFT_LIMIT]),
    )


def render_markdown_summary(
    *,
    status: RefreshStatus,
    source: CollectedSource | None,
    report: DriftReport | None,
) -> str:
    """Render a concise Markdown summary and PR recommendation."""
    lines = ["## Weekly Shard Durations Refresh", ""]
    if status != "refreshed" or report is None:
        lines.append(
            "- **Status**: `no_source_run` (no complete non-expired "
            + "`backend-shard-*` artifact set found on recent `main` or merged PR runs)"
        )
        lines.append(
            "- **Next step**: re-run manually via `workflow_dispatch` with a "
            + "specific `run_id` after the next backend CI run."
        )
        return "\n".join(lines) + "\n"

    if source is not None:
        lines.append(
            f"- **Source CI run**: `{source.run_id}` (`{source.origin}`, "
            + f"sha `{source.head_sha[:12]}`, {source.shard_count} shards, "
            + f"{len(source.junit_files)} JUnit files)"
        )
    lines.extend(
        [
            f"- **Manifest files**: {report.old_file_count} -> "
            + f"{report.new_file_count} (+{len(report.added_files)} added / "
            + f"-{len(report.removed_files)} pruned)",
            f"- **Total measured duration**: {report.total_seconds_old:.1f}s -> "
            + f"{report.total_seconds_new:.1f}s "
            + f"(drift `{report.total_relative_drift:.1%}`, threshold "
            + f"`{report.drift_threshold:.0%}`)",
            f"- **Drift exceeded**: `{str(report.drift_exceeded).lower()}`",
            "",
        ]
    )
    if report.drift_reasons:
        lines.append("### Drift Triggers")
        lines.extend(f"- {reason}" for reason in report.drift_reasons)
        lines.append("")
    if report.top_drifted_files:
        lines.extend(
            [
                "### Top Duration Deltas",
                "",
                "| Test File | Old (s) | New (s) | Delta (s) |",
                "|---|---:|---:|---:|",
            ]
        )
        for row in report.top_drifted_files:
            lines.append(
                f"| `{row.file}` | {row.old_seconds} | "
                + f"{row.new_seconds} | {row.delta_seconds} |"
            )
        lines.append("")

    if report.drift_exceeded:
        lines.extend(
            [
                "### PR Recommendation",
                "",
                "Download the `shard-durations-refresh-*` artifact and apply the "
                + "patch on a dedicated branch:",
                "",
                "```bash",
                "git apply shard-durations.patch",
                "task harness-check",
                "```",
                "",
            ]
        )
    else:
        lines.append("Manifest drift is within threshold; no PR update required.\n")
    return "\n".join(lines)


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        tmp_path.replace(target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _write_no_source_outcome(output_dir: Path) -> RefreshOutcome:
    summary = render_markdown_summary(
        status="no_source_run",
        source=None,
        report=None,
    )
    report_json = (
        json.dumps({"status": "no_source_run"}, indent=2, allow_nan=False) + "\n"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "shard_durations.json").unlink(missing_ok=True)
    (output_dir / "shard-durations.patch").unlink(missing_ok=True)
    _atomic_write_text(output_dir / "drift-summary.md", summary)
    _atomic_write_text(output_dir / "drift-report.json", report_json)
    return RefreshOutcome(
        status="no_source_run",
        source=None,
        report=None,
        output_dir=output_dir,
    )


def run_refresh(config: RefreshConfig) -> RefreshOutcome:
    """Compute a candidate manifest and drift artifacts without mutating the repo."""
    drift_threshold = _validate_positive_finite_float(
        "drift_threshold", config.drift_threshold
    )
    count_threshold = _validate_positive_int("count_threshold", config.count_threshold)
    if config.from_github:
        if not config.repo:
            raise ShardRefreshError("GITHUB_REPOSITORY or --repo is required")
        _validate_positive_int("shard_count", config.shard_count)
        if config.run_id is not None:
            _validate_positive_int("run_id", config.run_id)
    elif not config.junit_globs:
        raise ShardRefreshError("provide --junit-glob or --from-github")

    source: CollectedSource | None = None
    with tempfile.TemporaryDirectory(prefix="shard-refresh-") as scratch:
        scratch_dir = Path(scratch)
        resolved_globs = list(config.junit_globs)
        if config.from_github:
            source = collect_junit_from_github(
                repo=config.repo,
                shard_count=config.shard_count,
                dest_dir=scratch_dir / "junit",
                run_id=config.run_id,
            )
            if source is None:
                return _write_no_source_outcome(config.output_dir)
            resolved_globs = [str(scratch_dir / "junit" / "shard*-junit-*.xml")]

        try:
            old_durations = read_duration_manifest(config.manifest_path)
        except (ShardError, json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ShardRefreshError(
                f"invalid duration manifest {config.manifest_path}: {error}"
            ) from error
        old_text = (
            config.manifest_path.read_text(encoding="utf-8")
            if config.manifest_path.is_file()
            else "{}\n"
        )

        staged_manifest = scratch_dir / "shard_durations.json"
        if config.manifest_path.is_file():
            shutil.copyfile(config.manifest_path, staged_manifest)
        else:
            staged_manifest.write_text("{}\n", encoding="utf-8")

        new_durations = refresh_durations(
            resolved_globs,
            staged_manifest,
            root=config.repo_root,
            prune=True,
        )
        new_text = staged_manifest.read_text(encoding="utf-8")

    report = compute_drift_report(
        old_durations,
        new_durations,
        drift_threshold=drift_threshold,
        count_threshold=count_threshold,
    )
    resolved_manifest = config.manifest_path.resolve()
    resolved_root = config.repo_root.resolve()
    rel_manifest = (
        resolved_manifest.relative_to(resolved_root).as_posix()
        if resolved_manifest.is_relative_to(resolved_root)
        else "tooling/quality/shard_durations.json"
    )
    patch_text = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rel_manifest}",
            tofile=f"b/{rel_manifest}",
        )
    )
    payload: dict[str, object] = {
        "status": "refreshed",
        "source": (
            {
                "run_id": source.run_id,
                "head_sha": source.head_sha,
                "origin": source.origin,
                "shard_count": source.shard_count,
                "junit_file_count": len(source.junit_files),
            }
            if source is not None
            else None
        ),
        "report": asdict(report),
    }
    report_json = (
        json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    )
    summary = render_markdown_summary(
        status="refreshed",
        source=source,
        report=report,
    )

    config.output_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(config.output_dir / "shard_durations.json", new_text)
    _atomic_write_text(config.output_dir / "shard-durations.patch", patch_text)
    _atomic_write_text(config.output_dir / "drift-report.json", report_json)
    _atomic_write_text(config.output_dir / "drift-summary.md", summary)
    return RefreshOutcome(
        status="refreshed",
        source=source,
        report=report,
        output_dir=config.output_dir,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for weekly or local shard duration refresh."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=_REPO_ROOT)
    parser.add_argument("--manifest", type=Path, default=_DEFAULT_MANIFEST)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("build/shard-durations-refresh"),
    )
    parser.add_argument("--junit-glob", action="append", default=[])
    parser.add_argument("--from-github", action="store_true")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--shard-count", type=int, default=6)
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument(
        "--drift-threshold",
        type=float,
        default=_DEFAULT_DRIFT_THRESHOLD,
    )
    parser.add_argument(
        "--count-threshold",
        type=int,
        default=_DEFAULT_COUNT_THRESHOLD,
    )
    parser.add_argument("--github-summary", action="store_true")
    args = parser.parse_args(argv)

    outcome = run_refresh(
        RefreshConfig(
            repo_root=args.repo_root,
            manifest_path=args.manifest,
            output_dir=args.output_dir,
            junit_globs=tuple(args.junit_glob),
            from_github=args.from_github,
            repo=args.repo,
            shard_count=args.shard_count,
            run_id=args.run_id,
            drift_threshold=args.drift_threshold,
            count_threshold=args.count_threshold,
        )
    )
    summary_path = outcome.output_dir / "drift-summary.md"
    summary_text = summary_path.read_text(encoding="utf-8")
    if args.github_summary:
        step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if step_summary:
            with Path(step_summary).open("a", encoding="utf-8") as handle:
                handle.write(summary_text)
    sys.stdout.write(summary_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
