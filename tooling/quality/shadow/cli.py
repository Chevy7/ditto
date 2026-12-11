"""Unified CLI entrypoint for Phase 5A native toolchain shadow evaluation."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from tooling.quality.shadow.common import (
    REPO_ROOT,
    SCHEMA_VERSION,
    TrackReport,
    git_head_sha,
    host_platform_label,
    render_markdown_summary,
    utc_now_iso,
)
from tooling.quality.shadow.tach_shadow import run_tach_shadow
from tooling.quality.shadow.tsgo_shadow import run_tsgo_shadow
from tooling.quality.shadow.ty_shadow import run_ty_shadow


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m tooling.quality.shadow",
        description="Run read-only shadow benchmarks for ty, tsgo (TS 7.0), and tach.",
    )
    parser.add_argument(
        "--track",
        choices=("ty", "tach", "tsgo", "all"),
        default="all",
        help="Shadow evaluation track to run (default: all).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / ".cache" / "toolchain-shadow",
        help="Directory where JSON reports and Markdown summaries are written.",
    )
    parser.add_argument(
        "--skip-fault-probes",
        action="store_true",
        help="Skip synthetic fault-injection probes.",
    )
    parser.add_argument(
        "--github-summary",
        action="store_true",
        help="Append Markdown summary to $GITHUB_STEP_SUMMARY when set.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if parity != pass or any fault probe fails.",
    )
    return parser.parse_args(argv)


def _run_track(track: str, *, output_dir: Path, include_probes: bool) -> TrackReport:
    if track == "ty":
        return run_ty_shadow(root=REPO_ROOT, include_fault_probes=include_probes)
    if track == "tach":
        return run_tach_shadow(root=REPO_ROOT, include_fault_probes=include_probes)
    if track == "tsgo":
        return run_tsgo_shadow(
            root=REPO_ROOT,
            cache_dir=output_dir,
            include_fault_probes=include_probes,
        )
    msg = f"Unsupported track: {track}"
    raise ValueError(msg)


def _error_report(track: str, exc: Exception) -> TrackReport:
    return TrackReport(
        schema_version=SCHEMA_VERSION,
        track=track,
        commit_sha=git_head_sha(REPO_ROOT),
        timestamp_utc=utc_now_iso(),
        platform=host_platform_label(),
        tool_pin={"package": track, "version": "unknown"},
        baseline={"command": "", "exit_code": 1, "duration_ms": 0},
        candidate={"command": "", "exit_code": 1, "duration_ms": 0},
        speedup_ratio=None,
        parity={
            "status": "tool_error",
            "matched_count": 0,
            "candidate_only_count": 0,
            "baseline_only_count": 0,
            "candidate_only_extra": [],
            "baseline_only_missed": [],
        },
        fault_probes=[],
        notes=[f"Track runner raised {type(exc).__name__}: {exc}"],
    )


def _run_track_isolated(
    track: str,
    *,
    output_dir: Path,
    include_probes: bool,
) -> TrackReport:
    try:
        return _run_track(track, output_dir=output_dir, include_probes=include_probes)
    except Exception as exc:
        return _error_report(track, exc)


def _track_has_failure(report: TrackReport) -> bool:
    parity_status = str(report.parity.get("status", ""))
    probes_ok = all(bool(p.get("passed")) for p in report.fault_probes)
    return parity_status != "pass" or not probes_ok


def main(argv: list[str] | None = None) -> int:
    """Run shadow track(s), persist JSON + Markdown reports, and print summary."""
    args = _parse_args(argv)
    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    include_probes = not args.skip_fault_probes

    tracks = ("ty", "tach", "tsgo") if args.track == "all" else (args.track,)
    reports: list[TrackReport] = []
    for track in tracks:
        report = _run_track_isolated(
            track,
            output_dir=output_dir,
            include_probes=include_probes,
        )
        reports.append(report)
        report_path = output_dir / f"shadow-report-{track}.json"
        report_path.write_text(
            json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    summary_md = render_markdown_summary(reports)
    summary_path = output_dir / f"shadow-summary-{args.track}.md"
    summary_path.write_text(summary_md, encoding="utf-8")
    print(summary_md)

    if args.github_summary:
        gh_summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
        if gh_summary:
            with Path(gh_summary).open("a", encoding="utf-8") as handle:
                handle.write(summary_md)

    if args.strict and any(_track_has_failure(r) for r in reports):
        return 1
    return 0
