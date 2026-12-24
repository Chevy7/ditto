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
    steps_executed = len(raw_steps) if isinstance(raw_steps, list) else 0
    if conclusion == "success":
        return PlatformSmokeDiagnosis(
            PASSED, conclusion, steps_executed, False, "platform-smoke succeeded"
        )
    if conclusion == "skipped":
        return PlatformSmokeDiagnosis(
            SKIPPED, conclusion, steps_executed, False, "platform-smoke skipped"
        )
    if conclusion == "cancelled" and steps_executed == 0:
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
        f"(conclusion={conclusion or 'unknown'})",
    )


def classify_platform_smoke_gate_state(
    result: str, runner_started: str | bool
) -> PlatformSmokeDiagnosis:
    """Classify platform-smoke inside deep-gate using needs result + runner output."""
    norm = result.strip().lower()
    started = runner_started is True or (
        isinstance(runner_started, str) and runner_started.strip().lower() == "true"
    )
    if norm == "success":
        return PlatformSmokeDiagnosis(
            PASSED, norm, 1, False, "platform-smoke succeeded"
        )
    if norm == "skipped":
        return PlatformSmokeDiagnosis(SKIPPED, norm, 0, False, "platform-smoke skipped")
    if norm == "cancelled" and not started:
        return PlatformSmokeDiagnosis(
            INFRA_RUNNER_UNAVAILABLE,
            norm,
            0,
            True,
            "macos-15 runner unavailable before step execution "
            "(runner_started != true)",
        )
    return PlatformSmokeDiagnosis(
        TEST_OR_ENV_FAILURE,
        norm or "unknown",
        1 if started else 0,
        False,
        f"platform-smoke {norm or 'unknown'} (runner_started={started})",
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


def evaluate_redispatch_eligibility(
    run: Mapping[str, Any],
    jobs: Sequence[Mapping[str, Any]],
    *,
    existing_sha_runs: int,
    max_attempts: int = DEFAULT_MAX_REDISPATCH_ATTEMPTS,
) -> tuple[bool, PlatformSmokeDiagnosis, str]:
    """Decide if a failed main Deep CI run qualifies for bounded infra redispatch."""
    plat_job = find_platform_smoke_job(jobs)
    if plat_job is None:
        diag = PlatformSmokeDiagnosis(
            UNKNOWN, "missing", 0, False, "platform-smoke job not found in run"
        )
        return False, diag, diag.reason
    diag = classify_platform_smoke_job(plat_job)
    if not diag.eligible_for_redispatch:
        return False, diag, f"not infra starvation: {diag.reason}"

    branch = str(run.get("head_branch", ""))
    event = str(run.get("event", ""))
    if branch != "main" or event not in _REDISPATCH_EVENTS:
        return (
            False,
            diag,
            f"redispatch restricted to main push/dispatch (got {branch}/{event})",
        )

    other_failures = [
        str(j.get("name", "unknown"))
        for j in jobs
        if j is not plat_job
        and str(j.get("name", "")) != DEEP_GATE_JOB_NAME
        and str(j.get("conclusion") or "").lower() not in {"success", "skipped", ""}
    ]
    if other_failures:
        return (
            False,
            diag,
            f"other jobs also failed/cancelled: {', '.join(other_failures)}",
        )

    run_attempt = int(run.get("run_attempt") or 1)
    max_total = max(1, max_attempts + 1)
    if existing_sha_runs >= max_total or run_attempt >= max_total:
        return (
            False,
            diag,
            f"bounded retry limit reached (runs={existing_sha_runs}, "
            f"attempt={run_attempt}, max_total={max_total})",
        )
    return True, diag, "eligible for bounded same-SHA infra redispatch"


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

    head_sha = str(run.get("head_sha", ""))
    existing_runs = 1
    if head_sha:
        runs_raw = _gh_api(
            f"repos/{repo}/actions/workflows/deep-ci.yml/runs"
            f"?head_sha={head_sha}&per_page=50"
        )
        wf_runs = (
            runs_raw.get("workflow_runs", []) if isinstance(runs_raw, dict) else []
        )
        existing_runs = max(1, len(wf_runs))

    eligible, diag, detail = evaluate_redispatch_eligibility(
        run, jobs, existing_sha_runs=existing_runs, max_attempts=max_attempts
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
        "existing_sha_runs": existing_runs,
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

    cg = sub.add_parser("classify-gate")
    cg.add_argument("--result", required=True)
    cg.add_argument("--runner-started", default="")
    cg.add_argument("--output", type=Path, default=None)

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
    if args.cmd == "classify-gate":
        diag = classify_platform_smoke_gate_state(args.result, args.runner_started)
        _emit_payload(diag._asdict(), args.output)
        return 0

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
