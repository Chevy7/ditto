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
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from tooling.quality.test_shards import refresh_durations

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_MANIFEST = Path(__file__).with_name("shard_durations.json")
_JUNIT_FILENAME_RE = re.compile(r"^junit-[A-Za-z0-9_.-]+\.xml$")
_SHARD_ARTIFACT_RE = re.compile(r"^backend-shard-(\d+)-(\d+)$")
_MAX_MEMBER_BYTES = 32 * 1024 * 1024
_MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
_DEFAULT_DRIFT_THRESHOLD = 0.20
_DEFAULT_COUNT_THRESHOLD = 10
_DEFAULT_MIN_FILE_SECONDS = 2.0
_SIGNIFICANT_DRIFT_FILE_COUNT = 5
_TOP_DRIFT_LIMIT = 10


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
    top_drifted_files: tuple[dict[str, object], ...]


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

    status: str
    source: CollectedSource | None
    report: DriftReport | None
    output_dir: Path


def _gh_json(endpoint: str) -> object:
    """Invoke ``gh api`` for a JSON endpoint."""
    try:
        proc = subprocess.run(  # noqa: S603 - fixed gh binary and GitHub REST route
            ["gh", "api", endpoint],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as error:
        raise ShardRefreshError(f"gh api failed: {error}") from error
    if proc.returncode != 0:
        raise ShardRefreshError(
            f"gh api {endpoint} failed ({proc.returncode}): {proc.stderr.strip()[:400]}"
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise ShardRefreshError(f"malformed JSON from {endpoint}: {error}") from error


def _gh_bytes(endpoint: str) -> bytes:
    """Invoke ``gh api`` for a binary endpoint such as an artifact zip."""
    try:
        proc = subprocess.run(  # noqa: S603 - fixed gh binary and GitHub REST route
            ["gh", "api", endpoint],  # noqa: S607
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as error:
        raise ShardRefreshError(f"gh api failed: {error}") from error
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()[:300]
        raise ShardRefreshError(
            f"gh api {endpoint} failed ({proc.returncode}): {stderr}"
        )
    return proc.stdout


def extract_junit_files(
    archive_bytes: bytes, dest_dir: Path, *, shard_index: int
) -> list[Path]:
    """Safely extract ``junit-*.xml`` files from one shard artifact zip."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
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
                if info.file_size > _MAX_MEMBER_BYTES:
                    raise ShardRefreshError(
                        f"junit member exceeds size cap: {info.filename}"
                    )
                data = archive.read(info)
                total_bytes += len(data)
                if total_bytes > _MAX_ARCHIVE_BYTES:
                    raise ShardRefreshError("artifact archive exceeds size cap")
                target = dest_dir / f"shard{shard_index}-{basename}"
                target.write_bytes(data)
                extracted.append(target)
    except zipfile.BadZipFile as error:
        raise ShardRefreshError(f"invalid artifact zip: {error}") from error
    return sorted(extracted)


def _complete_shard_artifacts(
    repo: str, run_id: int, shard_count: int
) -> dict[int, int] | None:
    """Return ``{shard_index: artifact_id}`` iff all ``0..shard_count-1`` exist."""
    payload = _gh_json(f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100")
    if not isinstance(payload, dict):
        return None
    raw_artifacts = payload.get("artifacts")
    if not isinstance(raw_artifacts, list):
        return None
    found: dict[int, int] = {}
    for item in raw_artifacts:
        if not isinstance(item, dict) or item.get("expired") is True:
            continue
        name = item.get("name")
        artifact_id = item.get("id")
        if not isinstance(name, str) or not isinstance(artifact_id, int):
            continue
        match = _SHARD_ARTIFACT_RE.fullmatch(name)
        if not match or int(match.group(2)) != run_id:
            continue
        index = int(match.group(1))
        if 0 <= index < shard_count:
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
    junit_files: list[Path] = []
    for shard_index in sorted(artifacts):
        artifact_id = artifacts[shard_index]
        blob = _gh_bytes(f"repos/{repo}/actions/artifacts/{artifact_id}/zip")
        junit_files.extend(extract_junit_files(blob, dest_dir, shard_index=shard_index))
    if not junit_files:
        raise ShardRefreshError(
            f"run {run_id} shard artifacts contained zero junit-*.xml files"
        )
    return CollectedSource(
        run_id=run_id,
        head_sha=head_sha,
        origin=origin,
        shard_count=len(artifacts),
        junit_files=tuple(sorted(junit_files)),
    )


def _find_main_run_with_shards(
    repo: str, shard_count: int
) -> tuple[int, str, str, dict[int, int]] | None:
    runs_payload = _gh_json(
        f"repos/{repo}/actions/workflows/ci.yml/runs"
        + "?branch=main&status=success&per_page=30"
    )
    if isinstance(runs_payload, dict):
        workflow_runs = runs_payload.get("workflow_runs")
        if isinstance(workflow_runs, list):
            for run in workflow_runs:
                if not isinstance(run, dict):
                    continue
                run_id = run.get("id")
                head_sha = run.get("head_sha")
                event = run.get("event")
                if not isinstance(run_id, int) or not isinstance(head_sha, str):
                    continue
                artifacts = _complete_shard_artifacts(repo, run_id, shard_count)
                if artifacts is not None:
                    origin = f"main-{event}" if isinstance(event, str) else "main"
                    return run_id, head_sha, origin, artifacts
    return None


def _find_merged_pr_run_with_shards(
    repo: str, shard_count: int
) -> tuple[int, str, str, dict[int, int]] | None:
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
        and isinstance(pull.get("merge_commit_sha"), str)
        and isinstance(pull.get("number"), int)
    ]
    merged_pulls.sort(key=lambda pull: str(pull["merged_at"]), reverse=True)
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
        for run in workflow_runs:
            if not isinstance(run, dict) or not isinstance(run.get("id"), int):
                continue
            run_id = run["id"]
            artifacts = _complete_shard_artifacts(repo, run_id, shard_count)
            if artifacts is not None:
                return run_id, head_sha, f"merged-pr#{pull['number']}", artifacts
    return None


def collect_junit_from_github(
    *,
    repo: str,
    shard_count: int,
    dest_dir: Path,
    run_id: int | None = None,
) -> CollectedSource | None:
    """Download a complete set of shard JUnit XML files from GitHub Actions."""
    if run_id is not None:
        run_info = _gh_json(f"repos/{repo}/actions/runs/{run_id}")
        head_sha = (
            str(run_info.get("head_sha", "")) if isinstance(run_info, dict) else ""
        )
        artifacts = _complete_shard_artifacts(repo, run_id, shard_count)
        if artifacts is None:
            raise ShardRefreshError(
                f"run {run_id} does not expose all {shard_count} shard artifacts"
            )
        return _download_shards(
            repo,
            run_id=run_id,
            head_sha=head_sha,
            origin="workflow-dispatch-run-id",
            artifacts=artifacts,
            dest_dir=dest_dir,
        )

    candidate = _find_main_run_with_shards(repo, shard_count)
    if candidate is None:
        candidate = _find_merged_pr_run_with_shards(repo, shard_count)
    if candidate is None:
        return None
    found_run_id, head_sha, origin, artifacts = candidate
    return _download_shards(
        repo,
        run_id=found_run_id,
        head_sha=head_sha,
        origin=origin,
        artifacts=artifacts,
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
    old_keys = set(old_durations)
    new_keys = set(new_durations)
    added = tuple(sorted(new_keys - old_keys))
    removed = tuple(sorted(old_keys - new_keys))

    total_old = round(sum(old_durations.values()), 3)
    total_new = round(sum(new_durations.values()), 3)
    total_rel = abs(total_new - total_old) / max(total_old, 1.0)

    drifted_rows: list[dict[str, object]] = []
    max_file_rel = 0.0
    significant_count = 0
    for name in sorted(old_keys & new_keys):
        old_val = float(old_durations[name])
        new_val = float(new_durations[name])
        delta = round(new_val - old_val, 3)
        rel = abs(delta) / max(old_val, min_file_seconds)
        if max(old_val, new_val) >= min_file_seconds:
            max_file_rel = max(max_file_rel, rel)
            if abs(delta) >= min_file_seconds and rel >= drift_threshold:
                significant_count += 1
        if abs(delta) > 0.0:
            drifted_rows.append(
                {
                    "file": name,
                    "old_seconds": round(old_val, 3),
                    "new_seconds": round(new_val, 3),
                    "delta_seconds": delta,
                    "relative_drift": round(rel, 4),
                }
            )
    drifted_rows.sort(
        key=lambda row: abs(float(str(row["delta_seconds"]))),
        reverse=True,
    )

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
        old_file_count=len(old_durations),
        new_file_count=len(new_durations),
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
    status: str,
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
                f"| `{row['file']}` | {row['old_seconds']} | "
                + f"{row['new_seconds']} | {row['delta_seconds']} |"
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


def _read_manifest(path: Path) -> dict[str, float]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ShardRefreshError(f"manifest must be a JSON object: {path}")
    return {str(key): float(value) for key, value in raw.items()}


def run_refresh(config: RefreshConfig) -> RefreshOutcome:
    """Compute a candidate manifest and drift artifacts without mutating the repo."""
    config.output_dir.mkdir(parents=True, exist_ok=True)
    source: CollectedSource | None = None

    with tempfile.TemporaryDirectory(prefix="shard-refresh-") as scratch:
        scratch_dir = Path(scratch)
        resolved_globs = list(config.junit_globs)
        if config.from_github:
            if not config.repo:
                raise ShardRefreshError("GITHUB_REPOSITORY or --repo is required")
            source = collect_junit_from_github(
                repo=config.repo,
                shard_count=config.shard_count,
                dest_dir=scratch_dir / "junit",
                run_id=config.run_id,
            )
            if source is None:
                summary = render_markdown_summary(
                    status="no_source_run",
                    source=None,
                    report=None,
                )
                (config.output_dir / "drift-summary.md").write_text(
                    summary, encoding="utf-8"
                )
                (config.output_dir / "drift-report.json").write_text(
                    json.dumps({"status": "no_source_run"}, indent=2) + "\n",
                    encoding="utf-8",
                )
                return RefreshOutcome(
                    status="no_source_run",
                    source=None,
                    report=None,
                    output_dir=config.output_dir,
                )
            resolved_globs = [str(scratch_dir / "junit" / "shard*-junit-*.xml")]

        if not resolved_globs:
            raise ShardRefreshError("provide --junit-glob or --from-github")

        old_text = (
            config.manifest_path.read_text(encoding="utf-8")
            if config.manifest_path.is_file()
            else "{}\n"
        )
        old_durations = _read_manifest(config.manifest_path)
        candidate_manifest = config.output_dir / "shard_durations.json"
        if config.manifest_path.is_file():
            shutil.copyfile(config.manifest_path, candidate_manifest)
        else:
            candidate_manifest.write_text("{}\n", encoding="utf-8")

        new_durations = refresh_durations(
            resolved_globs,
            candidate_manifest,
            root=config.repo_root,
            prune=True,
        )
        new_text = candidate_manifest.read_text(encoding="utf-8")

    report = compute_drift_report(
        old_durations,
        new_durations,
        drift_threshold=config.drift_threshold,
        count_threshold=config.count_threshold,
    )
    resolved_manifest = config.manifest_path.resolve()
    resolved_root = config.repo_root.resolve()
    rel_manifest = (
        resolved_manifest.relative_to(resolved_root).as_posix()
        if resolved_manifest.is_relative_to(resolved_root)
        else "tooling/quality/shard_durations.json"
    )
    patch_lines = list(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rel_manifest}",
            tofile=f"b/{rel_manifest}",
        )
    )
    (config.output_dir / "shard-durations.patch").write_text(
        "".join(patch_lines), encoding="utf-8"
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
    (config.output_dir / "drift-report.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    summary = render_markdown_summary(
        status="refreshed",
        source=source,
        report=report,
    )
    (config.output_dir / "drift-summary.md").write_text(summary, encoding="utf-8")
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
    print(summary_text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
