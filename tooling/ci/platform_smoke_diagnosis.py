"""Classify macOS platform-smoke runner starvation vs real failures (pure stdlib)."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

INFRA_RUNNER_UNAVAILABLE = "INFRA_RUNNER_UNAVAILABLE"
TEST_OR_ENV_FAILURE = "TEST_OR_ENV_FAILURE"
PASSED = "PASSED"
SKIPPED = "SKIPPED"
UNKNOWN = "UNKNOWN"

PLATFORM_SMOKE_JOB_NAME = "Platform smoke (macos-arm64)"
DEEP_GATE_JOB_NAME = "Deep CI gate"
MACOS_GATE_JOB_NAME = "macOS platform gate"
_GATE_JOB_NAMES = frozenset({DEEP_GATE_JOB_NAME, MACOS_GATE_JOB_NAME})
DEFAULT_MAX_REDISPATCH_ATTEMPTS = 2
_REDISPATCH_EVENTS = frozenset({"push", "workflow_dispatch", "schedule"})
ACTIVE_STATUSES = frozenset(
    {"queued", "in_progress", "waiting", "requested", "pending"}
)
_ACTIVE_STATUSES = ACTIVE_STATUSES
_WORKFLOW_FILE_BY_NAME = {
    "Deep CI": "deep-ci.yml",
    "macOS Platform": "platform-macos.yml",
}


class PlatformSmokeDiagnosis(NamedTuple):
    """Structured classification for a macOS platform-smoke job outcome."""

    classification: str
    conclusion: str
    steps_executed: int
    eligible_for_redispatch: bool
    reason: str


class DiagnosisApiError(RuntimeError):
    """GitHub API lookup or redispatch failed."""


def classify_gate_job_result(result: str, *, runner_started: bool) -> str:
    """
    Preliminary gate hint from zero-permission ``needs.platform-smoke`` context.

    Zero-permission gate jobs (``permissions: {}``) cannot query the GitHub
    Actions Jobs API for ``runner_id`` or ``steps``; they always fail closed on
    any non-``success`` result and defer authoritative redispatch eligibility to
    :func:`classify_platform_smoke_job` / ``inspect-run`` / ``notify-event``.
    """
    norm = result.strip().lower()
    if norm == "success":
        return PASSED
    if norm == "skipped":
        return SKIPPED
    if norm == "cancelled" and not runner_started:
        return INFRA_RUNNER_UNAVAILABLE
    return TEST_OR_ENV_FAILURE


def classify_platform_smoke_job(job: Mapping[str, Any]) -> PlatformSmokeDiagnosis:
    """Classify a GitHub Actions job object for macOS platform-smoke."""
    conclusion = str(job.get("conclusion") or "").strip().lower()
    raw_steps = job.get("steps")
    if conclusion == "success":
        if not isinstance(raw_steps, list) or len(raw_steps) == 0:
            return PlatformSmokeDiagnosis(
                UNKNOWN,
                conclusion,
                0 if isinstance(raw_steps, list) else -1,
                False,
                "platform-smoke reported success without executed steps (fail-closed)",
            )
        return PlatformSmokeDiagnosis(
            PASSED, conclusion, len(raw_steps), False, "platform-smoke succeeded"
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
        and str(j.get("name", "")) not in _GATE_JOB_NAMES
        and str(j.get("conclusion") or "").strip().lower() not in {"success", "skipped"}
    ]


def _workflow_file_for_run(
    run: Mapping[str, Any], *, default: str = "deep-ci.yml"
) -> str:
    raw_path = str(run.get("path") or "").strip()
    if raw_path.endswith(".yml"):
        return Path(raw_path).name
    wf_name = str(run.get("name") or "").strip()
    return _WORKFLOW_FILE_BY_NAME.get(wf_name, default)


def _extract_jobs_list(doc: object) -> list[dict[str, Any]]:
    if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), list):
        raise DiagnosisApiError(
            "malformed jobs payload: missing 'jobs' list (fail-closed)"
        )
    return [j for j in doc["jobs"] if isinstance(j, dict)]


def _sibling_run_macos_outcome(
    sibling: Mapping[str, Any],
    *,
    is_active: bool,
    sibling_jobs_lookup: Callable[[int], Sequence[Mapping[str, Any]]] | None,
) -> str:
    """Classify sibling run as skipped, active, passed, attempted, or error."""
    run_ok = str(sibling.get("conclusion") or "").strip().lower() == "success"
    sib_jobs: Sequence[Mapping[str, Any]] | None = None
    inline_jobs = sibling.get("jobs")
    if isinstance(inline_jobs, list):
        sib_jobs = [j for j in inline_jobs if isinstance(j, dict)]
    elif sibling_jobs_lookup is not None:
        rid = int(sibling.get("id") or 0)
        if rid <= 0:
            return "error"
        try:
            sib_jobs = sibling_jobs_lookup(rid)
        except DiagnosisApiError:
            return "error"
    if sib_jobs is None:
        return "active" if is_active else ("passed" if run_ok else "attempted")
    plat = find_platform_smoke_job(sib_jobs)
    diag = classify_platform_smoke_job(plat) if plat is not None else None
    if diag is not None and diag.classification == SKIPPED:
        return "skipped"
    if is_active or diag is None:
        return "active" if is_active else "skipped"
    return "passed" if (run_ok and diag.classification == PASSED) else "attempted"


def _check_sha_run_history(
    run: Mapping[str, Any],
    sha_runs: Sequence[Mapping[str, Any]],
    *,
    max_attempts: int,
    sibling_jobs_lookup: Callable[[int], Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[bool, int, str]:
    current_id = int(run.get("id") or 0)
    main_runs = [
        r
        for r in sha_runs
        if str(r.get("head_branch", "")) == "main"
        and str(r.get("event", "")) in _REDISPATCH_EVENTS
    ]
    executed_runs: list[Mapping[str, Any]] = []
    saw_current = False
    for r in main_runs:
        rid = int(r.get("id") or 0)
        is_self = r is run or (current_id > 0 and rid == current_id)
        if is_self:
            saw_current = True
            executed_runs.append(r)
            continue
        is_active = str(r.get("status") or "").strip().lower() in _ACTIVE_STATUSES
        outcome = _sibling_run_macos_outcome(
            r, is_active=is_active, sibling_jobs_lookup=sibling_jobs_lookup
        )
        if outcome == "error":
            return (
                False,
                int(run.get("run_attempt") or 1),
                "failed to inspect sibling run jobs (fail-closed)",
            )
        if outcome == "skipped":
            continue
        if outcome == "active":
            return (
                False,
                int(run.get("run_attempt") or 1),
                "another main macOS run on this SHA is already active",
            )
        if outcome == "passed":
            attempts = sum(
                int(x.get("run_attempt") or 1) for x in [*executed_runs, r]
            ) + (0 if saw_current else int(run.get("run_attempt") or 1))
            return (
                False,
                attempts,
                "another main run on this SHA already passed macOS platform-smoke",
            )
        executed_runs.append(r)

    run_attempt = int(run.get("run_attempt") or 1)
    total_attempts = sum(int(r.get("run_attempt") or 1) for r in executed_runs) + (
        0 if saw_current else run_attempt
    )
    total_attempts = max(run_attempt, total_attempts)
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
    sibling_jobs_lookup: Callable[[int], Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[bool, PlatformSmokeDiagnosis, int, str]:
    """Decide if a completed main macOS run qualifies for bounded infra redispatch."""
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
        run,
        sha_runs,
        max_attempts=max_attempts,
        sibling_jobs_lookup=sibling_jobs_lookup,
    )
    return ok, diag, total_attempts, reason


def _http_gh_api(
    endpoint: str, *, token: str, method: str = "GET", timeout: int = 15
) -> object:
    api_base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    url = f"{api_base}/{endpoint.lstrip('/')}"
    req = urllib.request.Request(  # noqa: S310 - fixed GitHub API URL
        url,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read()
    except (
        OSError,
        urllib.error.URLError,
        http.client.HTTPException,
    ) as err:
        raise DiagnosisApiError(
            f"GitHub HTTP {method} {endpoint[:80]} failed: {err}"
        ) from err
    if not raw.strip():
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise DiagnosisApiError(f"malformed JSON from GitHub API: {err}") from err


def _gh_api(endpoint: str, *, method: str = "GET", timeout: int = 30) -> object:
    token = (
        os.environ.get("GH_TOKEN", "").strip()
        or os.environ.get("GITHUB_TOKEN", "").strip()
    )
    if token:
        return _http_gh_api(endpoint, token=token, method=method, timeout=timeout)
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


gh_api_json = _gh_api


def inspect_run(
    run_id: int,
    *,
    repo: str,
    max_attempts: int = DEFAULT_MAX_REDISPATCH_ATTEMPTS,
    redispatch: bool = False,
) -> dict[str, Any]:
    """Inspect a Deep CI or macOS Platform run, classify, and optionally rerun."""
    run_raw = _gh_api(f"repos/{repo}/actions/runs/{run_id}")
    run = run_raw if isinstance(run_raw, dict) else {}
    jobs = _extract_jobs_list(
        _gh_api(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")
    )

    head_sha = str(run.get("head_sha") or "").strip()
    wf_file = _workflow_file_for_run(run)
    sha_runs: list[dict[str, Any]] = []
    if head_sha:
        runs_raw = _gh_api(
            f"repos/{repo}/actions/workflows/{wf_file}/runs"
            f"?head_sha={head_sha}&per_page=50"
        )
        wf_runs = (
            runs_raw.get("workflow_runs", []) if isinstance(runs_raw, dict) else []
        )
        sha_runs = [r for r in wf_runs if isinstance(r, dict)]

    def _fetch_jobs(rid: int) -> list[dict[str, Any]]:
        return _extract_jobs_list(
            _gh_api(f"repos/{repo}/actions/runs/{rid}/jobs?per_page=100")
        )

    eligible, diag, total_attempts, detail = evaluate_redispatch_eligibility(
        run,
        jobs,
        sha_runs=sha_runs,
        max_attempts=max_attempts,
        sibling_jobs_lookup=_fetch_jobs,
    )
    redispatched = False
    if redispatch and eligible:
        _gh_api(f"repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs", method="POST")
        redispatched = True

    return {
        "run_id": run_id,
        "workflow": wf_file,
        "head_sha": head_sha,
        "classification": diag.classification,
        "conclusion": diag.conclusion,
        "steps_executed": diag.steps_executed,
        "eligible_for_redispatch": eligible,
        "total_main_attempts": total_attempts,
        "redispatched": redispatched,
        "reason": detail,
    }


def _classify_notify_platform_smoke(
    repo: str,
    run: Mapping[str, Any],
    *,
    api_get: Callable[[str], object] = _gh_api,
) -> dict[str, Any]:
    run_id = int(str(run.get("id") or 0))
    if not repo or run_id <= 0:
        return {}
    try:
        jobs = _extract_jobs_list(
            api_get(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")
        )
    except DiagnosisApiError:
        return {
            "platform_smoke_classification": UNKNOWN,
            "infra_redispatch_eligible": False,
        }
    if find_platform_smoke_job(jobs) is None:
        return {}
    head_sha = str(run.get("head_sha") or "").strip()
    wf_file = _workflow_file_for_run(run)
    sha_runs: list[dict[str, Any]] = []
    if head_sha:
        try:
            runs_doc = api_get(
                f"repos/{repo}/actions/workflows/{wf_file}/runs"
                f"?head_sha={head_sha}&per_page=50"
            )
            wf_runs = (
                runs_doc.get("workflow_runs", []) if isinstance(runs_doc, dict) else []
            )
            sha_runs = [r for r in wf_runs if isinstance(r, dict)]
        except DiagnosisApiError:
            diag = classify_platform_smoke_job(find_platform_smoke_job(jobs) or {})
            return {
                "platform_smoke_classification": diag.classification,
                "platform_smoke_conclusion": diag.conclusion,
                "platform_smoke_steps_executed": diag.steps_executed,
                "infra_redispatch_eligible": False,
            }

    def _fetch_sibling_jobs(rid: int) -> list[dict[str, Any]]:
        return _extract_jobs_list(
            api_get(f"repos/{repo}/actions/runs/{rid}/jobs?per_page=100")
        )

    eligible, diag, _, _ = evaluate_redispatch_eligibility(
        run,
        jobs,
        sha_runs=sha_runs or [dict(run)],
        sibling_jobs_lookup=_fetch_sibling_jobs,
    )
    return {
        "platform_smoke_classification": diag.classification,
        "platform_smoke_conclusion": diag.conclusion,
        "platform_smoke_steps_executed": diag.steps_executed,
        "infra_redispatch_eligible": eligible,
    }


def summarize_notify_event(
    event_name: str,
    payload: Mapping[str, Any],
    *,
    repo: str,
    api_get: Callable[[str], object] = _gh_api,
) -> dict[str, Any]:
    """Build machine-readable ``notify.yml`` event payload from single source."""
    if event_name == "pull_request_review":
        review = payload["review"]
        pr = payload["pull_request"]
        return {
            "event": "review-submitted",
            "pr": pr["number"],
            "state": review["state"],
            "reviewer": review["user"]["login"],
            "head_sha": pr["head"]["sha"],
            "url": review["html_url"],
        }
    run = payload["workflow_run"]
    prs = run.get("pull_requests") or [{}]
    summary: dict[str, Any] = {
        "event": "workflow-completed",
        "workflow": run["name"],
        "conclusion": run["conclusion"],
        "head_sha": run["head_sha"],
        "pr": prs[0].get("number") if prs and isinstance(prs[0], dict) else None,
        "url": run["html_url"],
    }
    if (
        str(run.get("name") or "") in _WORKFLOW_FILE_BY_NAME
        and run.get("conclusion") != "success"
    ):
        summary.update(_classify_notify_platform_smoke(repo, run, api_get=api_get))
    return summary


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

    ne = sub.add_parser("notify-event")
    ne.add_argument(
        "--event-name",
        default=os.environ.get("GITHUB_EVENT_NAME", ""),
        required=False,
    )
    ne.add_argument(
        "--event-path",
        type=Path,
        default=Path(os.environ.get("GITHUB_EVENT_PATH", "/dev/null")),
    )
    ne.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
    )
    ne.add_argument("--json-out", type=Path, default=None)
    ne.add_argument("--summary-out", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "notify-event":
        ev_payload = json.loads(args.event_path.read_text("utf-8"))
        summary = summarize_notify_event(
            args.event_name,
            ev_payload,
            repo=args.repo,
        )
        text = json.dumps(summary, sort_keys=True)
        sys.stdout.write(text + "\n")
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(text, encoding="utf-8")
        if args.summary_out is not None and str(args.summary_out).strip():
            args.summary_out.parent.mkdir(parents=True, exist_ok=True)
            with args.summary_out.open("a", encoding="utf-8") as sink:
                sink.write(text + "\n")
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
