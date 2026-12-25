"""
Exact-SHA release macOS proof and active-day scheduled patrol (Python 3.9+ stdlib).

Runs directly on ``ubuntu-latest`` host Python before toolchain setup in
``.github/workflows/platform-macos.yml`` and ``release.yml`` provenance gates.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from tooling.agent_harness.policy import classify_diff, clean_git_env
from tooling.ci.ci import diff_paths_with_modes
from tooling.ci.platform_smoke_diagnosis import (
    ACTIVE_STATUSES,
    PASSED,
    SKIPPED,
    DiagnosisApiError,
    classify_platform_smoke_job,
    find_platform_smoke_job,
    gh_api_json,
)

_FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_TRUSTED_RELEASE_WORKFLOWS = ("platform-macos.yml", "deep-ci.yml", "release.yml")
_TRUSTED_ACTIVE_DAY_WORKFLOWS = ("platform-macos.yml", "deep-ci.yml")
_UNTRUSTED_PR_EVENTS = frozenset({"pull_request", "pull_request_target"})


class ExecutedMacAttempt(NamedTuple):
    """One non-skipped macOS platform execution observed on a workflow run."""

    sort_key: tuple[str, int]
    workflow: str
    run_id: int
    head_sha: str
    passed: bool
    classification: str
    steps_executed: int


class MacPlatformDecision(NamedTuple):
    """Decision emitted to ``GITHUB_OUTPUT`` for ``platform-macos.yml``."""

    should_run: bool
    reason: str
    existing_proof: str
    proof_run_id: int | None
    baseline_sha: str


class MacPlatformProofError(RuntimeError):
    """Release provenance or GitHub API inspection failed closed."""


def _is_git_ancestor(cwd: Path, ancestor: str, descendant: str) -> bool:
    if not (_FULL_SHA_RE.fullmatch(ancestor) and _FULL_SHA_RE.fullmatch(descendant)):
        return False
    git = shutil.which("git") or "git"
    try:
        proc = subprocess.run(  # noqa: S603 - fixed git merge-base probe
            [git, "merge-base", "--is-ancestor", ancestor, descendant],
            cwd=cwd,
            env=clean_git_env(),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return proc.returncode == 0


def _verify_main_ancestor(
    cwd: Path, commit: str, main_ref: str = "origin/main"
) -> None:
    if not _FULL_SHA_RE.fullmatch(commit):
        raise MacPlatformProofError(f"invalid 40-char commit SHA: {commit!r}")
    git = shutil.which("git") or "git"
    try:
        proc = subprocess.run(  # noqa: S603 - fixed git merge-base probe
            [git, "merge-base", "--is-ancestor", commit, main_ref],
            cwd=cwd,
            env=clean_git_env(),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as err:
        raise MacPlatformProofError(
            f"git merge-base failed for {commit} against {main_ref}: {err}"
        ) from err
    if proc.returncode != 0:
        raise MacPlatformProofError(f"commit {commit} is not an ancestor of {main_ref}")


def _run_sort_key(run: Mapping[str, Any]) -> tuple[str, int]:
    ts = str(run.get("run_started_at") or run.get("created_at") or "")
    rid = int(run.get("id") or 0)
    return ts, rid


def _inspect_run_macos_attempt(
    repo: str,
    workflow: str,
    run: Mapping[str, Any],
    *,
    api_get: Callable[[str], object] | None = None,
) -> ExecutedMacAttempt | None:
    fetch = gh_api_json if api_get is None else api_get
    rid = int(run.get("id") or 0)
    sha = str(run.get("head_sha") or "").strip()
    if rid <= 0 or not _FULL_SHA_RE.fullmatch(sha):
        return None
    jobs_doc = fetch(f"repos/{repo}/actions/runs/{rid}/jobs?per_page=100")
    raw_jobs = jobs_doc.get("jobs", []) if isinstance(jobs_doc, dict) else []
    jobs = [j for j in raw_jobs if isinstance(j, dict)]
    run_conclusion = str(run.get("conclusion") or "").strip().lower()
    run_ok = run_conclusion == "success"
    plat = find_platform_smoke_job(jobs)
    diag = classify_platform_smoke_job(plat) if plat is not None else None
    if diag is None or diag.classification == SKIPPED:
        if workflow == "platform-macos.yml" and not run_ok:
            label = f"WORKFLOW_{run_conclusion.upper() or 'FAILED'}"
            return ExecutedMacAttempt(
                sort_key=_run_sort_key(run),
                workflow=workflow,
                run_id=rid,
                head_sha=sha,
                passed=False,
                classification=label,
                steps_executed=0,
            )
        return None
    passed = run_ok and diag.classification == PASSED and diag.steps_executed > 0
    return ExecutedMacAttempt(
        sort_key=_run_sort_key(run),
        workflow=workflow,
        run_id=rid,
        head_sha=sha,
        passed=passed,
        classification=diag.classification,
        steps_executed=diag.steps_executed,
    )


def _collect_workflow_macos_attempts(
    repo: str,
    wf: str,
    sha: str,
    *,
    current_run_id: int,
    api_get: Callable[[str], object],
) -> tuple[list[ExecutedMacAttempt], str | None]:
    doc = api_get(
        f"repos/{repo}/actions/workflows/{wf}/runs?head_sha={sha}&per_page=50"
    )
    raw_runs = doc.get("workflow_runs", []) if isinstance(doc, dict) else []
    out: list[ExecutedMacAttempt] = []
    for run in raw_runs:
        if not isinstance(run, dict):
            continue
        rid = int(run.get("id") or 0)
        same_sha = str(run.get("head_sha") or "").strip().lower() == sha
        ev = str(run.get("event") or "").strip().lower()
        if (
            rid <= 0
            or rid == current_run_id
            or not same_sha
            or ev in _UNTRUSTED_PR_EVENTS
        ):
            continue
        status = str(run.get("status") or "").strip().lower()
        if status in ACTIVE_STATUSES:
            return [], f"active_run_in_progress:{wf}:{rid}"
        if status == "completed":
            attempt = _inspect_run_macos_attempt(repo, wf, run, api_get=api_get)
            if attempt is not None:
                out.append(attempt)
    return out, None


def evaluate_exact_sha_release_proof(
    repo: str,
    target_sha: str,
    *,
    current_run_id: int = 0,
    api_get: Callable[[str], object] | None = None,
) -> MacPlatformDecision:
    """
    Decide whether ``target_sha`` already has valid exact-SHA macOS proof (`E3`).

    Reuses proof ONLY when at least one trusted non-PR workflow run on exact
    ``target_sha`` executed ``Platform smoke (macos-arm64)`` with ``steps > 0``
    and ``conclusion == 'success'``, no non-self run on ``target_sha`` is
    currently active, AND the chronologically latest executed Mac attempt on
    ``target_sha`` passed. Never borrows parent or child commit green status.
    """
    fetch = gh_api_json if api_get is None else api_get
    sha = target_sha.strip().lower()
    if not _FULL_SHA_RE.fullmatch(sha):
        raise MacPlatformProofError(f"invalid target SHA: {target_sha!r}")

    executed: list[ExecutedMacAttempt] = []
    for wf in _TRUSTED_RELEASE_WORKFLOWS:
        wf_attempts, active_reason = _collect_workflow_macos_attempts(
            repo, wf, sha, current_run_id=current_run_id, api_get=fetch
        )
        if active_reason is not None:
            return MacPlatformDecision(True, active_reason, "unproven", None, "")
        executed.extend(wf_attempts)

    if not executed:
        return MacPlatformDecision(
            True, "no_executed_macos_proof_for_exact_sha", "unproven", None, ""
        )

    executed.sort(key=lambda a: a.sort_key, reverse=True)
    latest = executed[0]
    if latest.passed:
        return MacPlatformDecision(
            should_run=False,
            reason=f"verified_exact_sha_macos_proof:{latest.workflow}:{latest.run_id}",
            existing_proof="verified",
            proof_run_id=latest.run_id,
            baseline_sha=sha,
        )
    return MacPlatformDecision(
        should_run=True,
        reason=(
            f"latest_exact_sha_macos_attempt_not_green:"
            f"{latest.workflow}:{latest.run_id}:{latest.classification}"
        ),
        existing_proof="unproven",
        proof_run_id=None,
        baseline_sha="",
    )


def _find_latest_passing_main_macos_sha(
    repo: str,
    *,
    current_run_id: int = 0,
    api_get: Callable[[str], object] | None = None,
) -> tuple[str, int] | None:
    fetch = gh_api_json if api_get is None else api_get
    candidates: list[tuple[tuple[str, int], str, dict[str, Any]]] = []
    for wf in _TRUSTED_ACTIVE_DAY_WORKFLOWS:
        doc = fetch(
            f"repos/{repo}/actions/workflows/{wf}/runs"
            f"?branch=main&status=success&per_page=25"
        )
        raw_runs = doc.get("workflow_runs", []) if isinstance(doc, dict) else []
        for run in raw_runs:
            if not isinstance(run, dict):
                continue
            rid = int(run.get("id") or 0)
            if rid <= 0 or rid == current_run_id:
                continue
            if str(run.get("head_branch") or "") != "main":
                continue
            if str(run.get("event") or "").strip().lower() in _UNTRUSTED_PR_EVENTS:
                continue
            candidates.append((_run_sort_key(run), wf, run))

    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, wf, run in candidates:
        attempt = _inspect_run_macos_attempt(repo, wf, run, api_get=fetch)
        if attempt is not None and attempt.passed:
            return attempt.head_sha, attempt.run_id
    return None


def evaluate_active_day_schedule(
    repo: str,
    target_sha: str,
    *,
    repo_root: Path,
    current_run_id: int = 0,
    api_get: Callable[[str], object] | None = None,
) -> MacPlatformDecision:
    """
    Decide whether active-day scheduled patrol needs a macOS runner (`B3.2` / `D2`).

    Skips macOS runner allocation ONLY when a prior ``main`` run actually
    executed and passed ``Platform smoke (macos-arm64)``, that commit is an
    ancestor of ``target_sha``, and the cumulative diff contains solely
    regular-mode ``docs`` or ``skills`` paths (or zero diff). Fails closed
    (``should_run=True``) on API error, missing history, or any code/mode diff.
    """
    fetch = gh_api_json if api_get is None else api_get
    sha = target_sha.strip().lower()
    if not _FULL_SHA_RE.fullmatch(sha):
        return MacPlatformDecision(
            True, "invalid_target_sha_fail_closed", "unproven", None, ""
        )
    try:
        prior = _find_latest_passing_main_macos_sha(
            repo, current_run_id=current_run_id, api_get=fetch
        )
    except DiagnosisApiError as err:
        return MacPlatformDecision(
            True, f"api_lookup_failed_fail_closed:{err}", "unproven", None, ""
        )
    if prior is None:
        return MacPlatformDecision(
            True, "no_prior_passing_macos_proof_on_main", "unproven", None, ""
        )
    base_sha, base_run_id = prior
    if base_sha == sha:
        return MacPlatformDecision(
            False,
            f"head_already_verified_on_macos:{base_run_id}",
            "verified",
            base_run_id,
            base_sha,
        )
    paths, diff_full = (
        diff_paths_with_modes(base_sha, sha, cwd=repo_root)
        if _is_git_ancestor(repo_root, base_sha, sha)
        else ([], True)
    )
    docs_or_skills = not diff_full and (
        not paths or classify_diff(paths) in {"docs", "skills"}
    )
    if docs_or_skills:
        return MacPlatformDecision(
            False,
            f"no_code_changes_since_last_macos_proof:{base_sha[:12]}",
            "unproven",
            base_run_id,
            base_sha,
        )
    return MacPlatformDecision(
        True,
        f"code_changes_since_last_macos_proof:{base_sha[:12]}",
        "unproven",
        None,
        base_sha,
    )


def _sanitize_output_value(value: object) -> str:
    return " ".join(str(value).replace("\0", " ").splitlines()).strip()


def _write_decision(decision: MacPlatformDecision, output: Path | None) -> None:
    lines = (
        f"should_run={str(decision.should_run).lower()}\n"
        f"reason={_sanitize_output_value(decision.reason)}\n"
        f"existing_proof={_sanitize_output_value(decision.existing_proof)}\n"
        f"proof_run_id={_sanitize_output_value(decision.proof_run_id or '')}\n"
        f"baseline_sha={_sanitize_output_value(decision.baseline_sha)}\n"
    )
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("a", encoding="utf-8") as fh:
            fh.write(lines)
    sys.stdout.write(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for ``platform-macos.yml`` and release proof checks."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    dec = sub.add_parser("decide")
    dec.add_argument(
        "--mode",
        choices=("always", "release", "active-day"),
        required=True,
    )
    dec.add_argument("--commit", required=True)
    dec.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", "Chevy7/ditto"),
    )
    dec.add_argument("--root", type=Path, default=Path.cwd())
    dec.add_argument("--main-ref", default="origin/main")
    dec.add_argument("--verify-main-ancestor", action="store_true")
    dec.add_argument(
        "--current-run-id",
        type=int,
        default=int(os.environ.get("GITHUB_RUN_ID") or 0),
    )
    dec.add_argument("--output", type=Path, default=None)

    args = parser.parse_args(argv)
    try:
        if args.mode == "always":
            decision = MacPlatformDecision(
                True, "explicit_always_mode", "unproven", None, ""
            )
        elif args.mode == "release":
            if args.verify_main_ancestor:
                _verify_main_ancestor(
                    args.root, args.commit.strip().lower(), args.main_ref
                )
            decision = evaluate_exact_sha_release_proof(
                args.repo,
                args.commit,
                current_run_id=args.current_run_id,
            )
        else:
            decision = evaluate_active_day_schedule(
                args.repo,
                args.commit,
                repo_root=args.root,
                current_run_id=args.current_run_id,
            )
    except (MacPlatformProofError, DiagnosisApiError) as err:
        sys.stderr.write(f"macos-platform-proof failed: {err}\n")
        return 1

    _write_decision(decision, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
