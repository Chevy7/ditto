"""Classify macOS platform-smoke runner starvation vs real failures (pure stdlib)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

INFRA_RUNNER_UNAVAILABLE = "INFRA_RUNNER_UNAVAILABLE"
TEST_OR_ENV_FAILURE = "TEST_OR_ENV_FAILURE"
PASSED = "PASSED"
SKIPPED = "SKIPPED"
UNKNOWN = "UNKNOWN"

PLATFORM_SMOKE_JOB_NAME = "Platform smoke (macos-arm64)"
DEEP_GATE_JOB_NAME = "Deep CI gate"
DEFAULT_MAX_REDISPATCH_ATTEMPTS = 2
_REDISPATCH_EVENTS = frozenset({"push", "workflow_dispatch"})
_ACTIVE_STATUSES = frozenset(
    {"queued", "in_progress", "waiting", "requested", "pending"}
)


class PlatformSmokeDiagnosis(NamedTuple):
    """Structured classification for a macOS platform-smoke job outcome."""

    classification: str
    conclusion: str
    steps_executed: int
    eligible_for_redispatch: bool
    reason: str


class DiagnosisApiError(RuntimeError):
    """GitHub API lookup or redispatch failed."""


def classify_platform_smoke_job(job: Mapping[str, Any]) -> PlatformSmokeDiagnosis:
    """Classify a GitHub Actions job object for macOS platform-smoke."""
    conclusion = str(job.get("conclusion") or "").strip().lower()
    raw_steps = job.get("steps")
    if conclusion == "success":
        steps_n = len(raw_steps) if isinstance(raw_steps, list) else 0
        return PlatformSmokeDiagnosis(
            PASSED, conclusion, steps_n, False, "platform-smoke succeeded"
        )
    if conclusion == "skipped":
        return PlatformSmokeDiagnosis(
            SKIPPED, conclusion, 0, False, "platform-smoke skipped"
        )
    if not isinstance(raw_steps, list):
        return PlatformSmokeDiagnosis(
            UNKNOWN,
            conclusion or "unknown",
            -1,
            False,
            "platform-smoke job payload missing steps list (fail-closed)",
        )
    steps_executed = len(raw_steps)
    runner_assigned = bool(job.get("runner_id")) or bool(
        str(job.get("runner_name") or "").strip()
    )
    if conclusion == "cancelled" and steps_executed == 0 and not runner_assigned:
        return PlatformSmokeDiagnosis(
            INFRA_RUNNER_UNAVAILABLE,
            conclusion,
            0,
            True,
            "macos-15 runner unavailable before step execution (steps == 0)",
        )
    return PlatformSmokeDiagnosis(
        TEST_OR_ENV_FAILURE,
        conclusion or "unknown",
        steps_executed,
        False,
        f"platform-smoke failed/aborted after {steps_executed} step(s) "
        f"(conclusion={conclusion or 'unknown'}, runner_assigned={runner_assigned})",
    )


def find_platform_smoke_job(
    jobs: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """Locate the macOS platform-smoke job in a Deep CI jobs listing."""
    for job in jobs:
        name = str(job.get("name", ""))
        if name == PLATFORM_SMOKE_JOB_NAME or "platform smoke" in name.lower():
            return job
    return None


def _blocking_sibling_jobs(
    jobs: Sequence[Mapping[str, Any]], plat_job: Mapping[str, Any]
) -> list[str]:
    return [
        str(j.get("name", "unknown"))
        for j in jobs
        if j is not plat_job
        and str(j.get("name", "")) != DEEP_GATE_JOB_NAME
        and str(j.get("conclusion") or "").strip().lower() not in {"success", "skipped"}
    ]


def _check_sha_run_history(
    run: Mapping[str, Any],
    sha_runs: Sequence[Mapping[str, Any]],
    *,
    max_attempts: int,
) -> tuple[bool, int, str]:
    main_runs = [
        r
        for r in sha_runs
        if str(r.get("head_branch", "")) == "main"
        and str(r.get("event", "")) in _REDISPATCH_EVENTS
    ]
    if any(str(r.get("conclusion") or "").lower() == "success" for r in main_runs):
        return (
            False,
            sum(int(r.get("run_attempt") or 1) for r in main_runs),
            "another main Deep CI run on this SHA already succeeded",
        )
    if any(str(r.get("status") or "").lower() in _ACTIVE_STATUSES for r in main_runs):
        return (
            False,
            sum(int(r.get("run_attempt") or 1) for r in main_runs),
            "another main Deep CI run on this SHA is already active",
        )
    run_attempt = int(run.get("run_attempt") or 1)
    total_attempts = max(
        run_attempt, sum(int(r.get("run_attempt") or 1) for r in main_runs)
    )
    max_total = max(1, max_attempts + 1)
    if total_attempts >= max_total:
        return (
            False,
            total_attempts,
            f"bounded retry limit reached (attempts={total_attempts}, "
            f"max_total={max_total})",
        )
    return True, total_attempts, "eligible for bounded same-SHA infra redispatch"


def _run_precondition_error(
    run: Mapping[str, Any],
    jobs: Sequence[Mapping[str, Any]],
    plat_job: Mapping[str, Any],
) -> str | None:
    if not str(run.get("head_sha") or "").strip():
        return "run missing head_sha (fail-closed)"
    if str(run.get("status") or "").strip().lower() != "completed":
        return "run is not completed yet"
    branch, event = str(run.get("head_branch", "")), str(run.get("event", ""))
    if branch != "main" or event not in _REDISPATCH_EVENTS:
        return f"redispatch restricted to main push/dispatch (got {branch}/{event})"
    if blockers := _blocking_sibling_jobs(jobs, plat_job):
        return f"other jobs failed, cancelled, or incomplete: {', '.join(blockers)}"
    return None


def evaluate_redispatch_eligibility(
    run: Mapping[str, Any],
    jobs: Sequence[Mapping[str, Any]],
    *,
    sha_runs: Sequence[Mapping[str, Any]],
    max_attempts: int = DEFAULT_MAX_REDISPATCH_ATTEMPTS,
) -> tuple[bool, PlatformSmokeDiagnosis, int, str]:
    """Decide if a completed main Deep CI run qualifies for bounded infra redispatch."""
    plat_job = find_platform_smoke_job(jobs)
    if plat_job is None:
        diag = PlatformSmokeDiagnosis(
            UNKNOWN, "missing", -1, False, "platform-smoke job not found in run"
        )
        return False, diag, 0, diag.reason
    diag = classify_platform_smoke_job(plat_job)
    if not diag.eligible_for_redispatch:
        return False, diag, 0, f"not infra starvation: {diag.reason}"
    if err := _run_precondition_error(run, jobs, plat_job):
        return False, diag, 0, err
    ok, total_attempts, reason = _check_sha_run_history(
        run, sha_runs, max_attempts=max_attempts
    )
    return ok, diag, total_attempts, reason


def _gh_api(endpoint: str, *, method: str = "GET", timeout: int = 30) -> object:
    gh = shutil.which("gh") or "gh"
    cmd = [gh, "api", endpoint]
    if method != "GET":
        cmd = [gh, "api", "-X", method, endpoint]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed gh api call
            cmd, capture_output=True, timeout=timeout, check=False
        )
    except (subprocess.TimeoutExpired, OSError) as err:
        raise DiagnosisApiError(f"gh api failed: {err}") from err
    if proc.returncode != 0:
        msg = proc.stderr.decode(errors="replace").strip()[:300]
        raise DiagnosisApiError(f"gh api {method} {endpoint[:80]} failed: {msg}")
    if not proc.stdout.strip():
        return {}
    try:
        return json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise DiagnosisApiError(f"malformed JSON from gh api: {err}") from err


def inspect_run(
    run_id: int,
    *,
    repo: str,
    max_attempts: int = DEFAULT_MAX_REDISPATCH_ATTEMPTS,
    redispatch: bool = False,
) -> dict[str, Any]:
    """Inspect a Deep CI run, classify platform-smoke, and optionally rerun jobs."""
    run_raw = _gh_api(f"repos/{repo}/actions/runs/{run_id}")
    run = run_raw if isinstance(run_raw, dict) else {}
    jobs_raw = _gh_api(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")
    jobs_list = jobs_raw.get("jobs", []) if isinstance(jobs_raw, dict) else []
    jobs = [j for j in jobs_list if isinstance(j, dict)]

    head_sha = str(run.get("head_sha") or "").strip()
    sha_runs: list[dict[str, Any]] = []
    if head_sha:
        runs_raw = _gh_api(
            f"repos/{repo}/actions/workflows/deep-ci.yml/runs"
            f"?head_sha={head_sha}&per_page=50"
        )
        wf_runs = (
            runs_raw.get("workflow_runs", []) if isinstance(runs_raw, dict) else []
        )
        sha_runs = [r for r in wf_runs if isinstance(r, dict)]

    eligible, diag, total_attempts, detail = evaluate_redispatch_eligibility(
        run, jobs, sha_runs=sha_runs, max_attempts=max_attempts
    )
    redispatched = False
    if redispatch and eligible:
        _gh_api(f"repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs", method="POST")
        redispatched = True

    return {
        "run_id": run_id,
        "head_sha": head_sha,
        "classification": diag.classification,
        "conclusion": diag.conclusion,
        "steps_executed": diag.steps_executed,
        "eligible_for_redispatch": eligible,
        "total_main_attempts": total_attempts,
        "redispatched": redispatched,
        "reason": detail,
    }


def _emit_payload(payload: Mapping[str, Any], output: Path | None) -> None:
    text = json.dumps(payload, sort_keys=True)
    sys.stdout.write(text + "\n")
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for platform-smoke classification and bounded redispatch."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    ir = sub.add_parser("inspect-run")
    ir.add_argument("--run-id", type=int, required=True)
    ir.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", "Chevy7/ditto"),
    )
    ir.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_REDISPATCH_ATTEMPTS)
    ir.add_argument("--redispatch", action="store_true")
    ir.add_argument("--output", type=Path, default=None)

    args = parser.parse_args(argv)
    payload = inspect_run(
        args.run_id,
        repo=args.repo,
        max_attempts=args.max_attempts,
        redispatch=args.redispatch,
    )
    _emit_payload(payload, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
