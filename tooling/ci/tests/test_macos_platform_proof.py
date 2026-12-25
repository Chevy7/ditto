"""Tests for exact-SHA release macOS proof and active-day scheduled patrol (`E3`)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from tooling.agent_harness.policy import clean_git_env
from tooling.ci import macos_platform_proof as mpp
from tooling.ci.platform_smoke_diagnosis import DiagnosisApiError

ROOT = Path(__file__).resolve().parents[3]


def _git(cwd: Path, *args: str) -> str:
    git = shutil.which("git")
    assert git is not None
    return subprocess.check_output(  # noqa: S603
        [git, *args], cwd=cwd, env=clean_git_env(), text=True
    ).strip()


def _commit(
    cwd: Path, rel: str, body: str, msg: str, *, mode: int | None = None
) -> str:
    target = cwd / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    if mode is not None:
        target.chmod(mode)
    _git(cwd, "add", ".")
    _git(cwd, "commit", "-qm", msg)
    return _git(cwd, "rev-parse", "HEAD")


def _run_platform_gate(
    env_overrides: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    wf = yaml.safe_load(
        (ROOT / ".github/workflows/platform-macos.yml").read_text("utf-8")
    )
    script = wf["jobs"]["platform-gate"]["steps"][0]["run"]
    bash = shutil.which("bash")
    assert bash is not None
    return subprocess.run(  # noqa: S603
        [bash, "-c", script],
        env={**os.environ, **env_overrides},
        capture_output=True,
        text=True,
        check=False,
    )


def test_release_exact_sha_proof_enforces_e3_primary_and_adjacent_boundaries(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for a in (
        ("init", "-b", "main"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(repo, *a)
    sha_a = _commit(repo, "packages/kernel/src/a.py", "x = 1\n", "code A")
    sha_b = _commit(repo, "docs/note.md", "docs B\n", "docs B")
    _git(repo, "update-ref", "refs/remotes/origin/main", sha_b)

    # E3 Primary Example: A has passing (or starved) Mac run, child docs commit B has
    # green Deep CI where Platform smoke was SKIPPED -> B MUST NOT borrow A's proof
    # or B's skipped Deep CI; it requires inline Mac execution (should_run=True)!
    wf_pm = (
        f"repos/o/r/actions/workflows/platform-macos.yml/runs"
        f"?head_sha={sha_b}&per_page=50"
    )
    wf_rel = (
        f"repos/o/r/actions/workflows/release.yml/runs?head_sha={sha_b}&per_page=50"
    )
    wf_deep = (
        f"repos/o/r/actions/workflows/deep-ci.yml/runs?head_sha={sha_b}&per_page=50"
    )
    routes: dict[str, Any] = {
        wf_pm: {"workflow_runs": []},
        wf_rel: {"workflow_runs": []},
        wf_deep: {
            "workflow_runs": [
                {
                    "id": 201,
                    "head_sha": sha_b,
                    "head_branch": "main",
                    "event": "push",
                    "status": "completed",
                    "conclusion": "success",
                    "created_at": "2026-12-25T02:00:00Z",
                }
            ]
        },
        "repos/o/r/actions/runs/201/jobs?per_page=100": {
            "jobs": [
                {
                    "name": "Platform smoke (macos-arm64)",
                    "conclusion": "skipped",
                    "steps": [],
                }
            ]
        },
    }
    dec_b = mpp.evaluate_exact_sha_release_proof(
        "o/r", sha_b, api_get=lambda ep: routes[ep]
    )
    assert dec_b.should_run is True
    assert dec_b.existing_proof == "unproven"

    # E3 Adjacent Boundary 1: exact SHA B runs manual platform-macos.yml (steps > 0,
    # conclusion == "success") -> release reuses verified proof without re-queueing!
    routes[
        f"repos/o/r/actions/workflows/platform-macos.yml/runs?head_sha={sha_b}&per_page=50"
    ] = {
        "workflow_runs": [
            {
                "id": 305,
                "head_sha": sha_b,
                "head_branch": "main",
                "event": "workflow_dispatch",
                "status": "completed",
                "conclusion": "success",
                "created_at": "2026-12-25T03:00:00Z",
            }
        ]
    }
    routes["repos/o/r/actions/runs/305/jobs?per_page=100"] = {
        "jobs": [
            {
                "name": "Platform smoke (macos-arm64)",
                "conclusion": "success",
                "steps": [
                    {
                        "name": "Run unified macOS platform suite",
                        "conclusion": "success",
                    }
                ],
            }
        ]
    }
    dec_verified = mpp.evaluate_exact_sha_release_proof(
        "o/r", sha_b, api_get=lambda ep: routes[ep]
    )
    assert dec_verified.should_run is False
    assert dec_verified.existing_proof == "verified"
    assert dec_verified.proof_run_id == 305

    # E3 Adjacent Boundary 2: newer failed/cancelled Mac attempt (309) on exact SHA B
    # invalidates older green 305 and forces fresh inline Mac verification!
    routes[
        f"repos/o/r/actions/workflows/platform-macos.yml/runs?head_sha={sha_b}&per_page=50"
    ]["workflow_runs"].append(
        {
            "id": 309,
            "head_sha": sha_b,
            "head_branch": "main",
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "failure",
            "created_at": "2026-12-25T04:00:00Z",
        }
    )
    routes["repos/o/r/actions/runs/309/jobs?per_page=100"] = {
        "jobs": [
            {
                "name": "Platform smoke (macos-arm64)",
                "conclusion": "cancelled",
                "steps": [],
            }
        ]
    }
    dec_invalidated = mpp.evaluate_exact_sha_release_proof(
        "o/r", sha_b, api_get=lambda ep: routes[ep]
    )
    assert dec_invalidated.should_run is True
    assert dec_invalidated.existing_proof == "unproven"
    assert "309" in dec_invalidated.reason

    # E3 Adjacent Boundary 3: newer failed/cancelled platform-macos.yml run in
    # precheck (where Platform smoke was skipped) ALSO invalidates older green 305!
    routes["repos/o/r/actions/runs/309/jobs?per_page=100"] = {
        "jobs": [
            {
                "name": "Select macOS platform execution",
                "conclusion": "cancelled",
                "steps": [],
            },
            {
                "name": "Platform smoke (macos-arm64)",
                "conclusion": "skipped",
                "steps": [],
            },
        ]
    }
    dec_precheck_fail = mpp.evaluate_exact_sha_release_proof(
        "o/r", sha_b, api_get=lambda ep: routes[ep]
    )
    assert dec_precheck_fail.should_run is True
    assert dec_precheck_fail.existing_proof == "unproven"
    assert "309" in dec_precheck_fail.reason

    # Non-main branch commit fails closed under --verify-main-ancestor.
    _git(repo, "checkout", "-b", "rogue", sha_a)
    rogue_sha = _commit(repo, "packages/kernel/src/rogue.py", "y = 2\n", "rogue")
    out_file = tmp_path / "gh-out.txt"
    with patch.object(mpp, "gh_api_json", side_effect=lambda ep: routes[ep]):
        assert (
            mpp.main(
                [
                    "decide",
                    "--mode",
                    "release",
                    "--verify-main-ancestor",
                    "--root",
                    str(repo),
                    "--commit",
                    rogue_sha,
                    "--repo",
                    "o/r",
                    "--output",
                    str(out_file),
                ]
            )
            == 1
        )
    assert not out_file.exists()


def test_active_day_schedule_accumulates_diff_from_last_executed_macos_sha(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for a in (
        ("init", "-b", "main"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(repo, *a)
    s1 = _commit(repo, "packages/kernel/src/k.py", "v = 1\n", "s1 verified mac")
    s2 = _commit(repo, "packages/kernel/src/k.py", "v = 2\n", "s2 code change")
    s3 = _commit(repo, "docs/guide.md", "docs after code\n", "s3 docs")

    # Even if s3 had a green schedule run (402) that SKIPPED platform-smoke,
    # active-day patrol ignores skipped runs, anchors at last EXECUTED Mac run (401@s1),
    # sees s2's code change in cumulative s1..s3, and schedules Mac (should_run=True)!
    pm_ok_ep = (
        "repos/o/r/actions/workflows/platform-macos.yml/runs"
        "?branch=main&status=success&per_page=25"
    )
    deep_ok_ep = (
        "repos/o/r/actions/workflows/deep-ci.yml/runs"
        "?branch=main&status=success&per_page=25"
    )
    routes: dict[str, Any] = {
        pm_ok_ep: {
            "workflow_runs": [
                {
                    "id": 402,
                    "head_sha": s3,
                    "head_branch": "main",
                    "event": "schedule",
                    "status": "completed",
                    "conclusion": "success",
                    "created_at": "2026-12-25T10:00:00Z",
                },
                {
                    "id": 401,
                    "head_sha": s1,
                    "head_branch": "main",
                    "event": "schedule",
                    "status": "completed",
                    "conclusion": "success",
                    "created_at": "2026-12-24T10:00:00Z",
                },
            ]
        },
        deep_ok_ep: {"workflow_runs": []},
        "repos/o/r/actions/runs/402/jobs?per_page=100": {
            "jobs": [
                {
                    "name": "Platform smoke (macos-arm64)",
                    "conclusion": "skipped",
                    "steps": [],
                }
            ]
        },
        "repos/o/r/actions/runs/401/jobs?per_page=100": {
            "jobs": [
                {
                    "name": "Platform smoke (macos-arm64)",
                    "conclusion": "success",
                    "steps": [{"name": "verify", "conclusion": "success"}],
                }
            ]
        },
    }
    _ = s2
    dec_cum_code = mpp.evaluate_active_day_schedule(
        "o/r", s3, repo_root=repo, api_get=lambda ep: routes[ep]
    )
    assert dec_cum_code.should_run is True
    assert dec_cum_code.baseline_sha == s1

    # Once s3 itself executes and passes Mac (403@s3), a subsequent docs+skills
    # sequence s4 -> s5 skips Mac runner allocation cleanly (should_run=False)!
    s4 = _commit(repo, "docs/guide.md", "docs v2\n", "s4 docs")
    s5 = _commit(repo, ".agents/skills/ditto-pit-safety/SKILL.md", "s\n", "s5 skill")
    _ = s4
    routes[
        "repos/o/r/actions/workflows/platform-macos.yml/runs?branch=main&status=success&per_page=25"
    ]["workflow_runs"].insert(
        0,
        {
            "id": 403,
            "head_sha": s3,
            "head_branch": "main",
            "event": "schedule",
            "status": "completed",
            "conclusion": "success",
            "created_at": "2026-12-25T17:23:00Z",
        },
    )
    routes["repos/o/r/actions/runs/403/jobs?per_page=100"] = {
        "jobs": [
            {
                "name": "Platform smoke (macos-arm64)",
                "conclusion": "success",
                "steps": [{"name": "verify", "conclusion": "success"}],
            }
        ]
    }
    dec_docs_only = mpp.evaluate_active_day_schedule(
        "o/r", s5, repo_root=repo, api_get=lambda ep: routes[ep]
    )
    assert dec_docs_only.should_run is False
    assert dec_docs_only.baseline_sha == s3

    # Executable permission bit on a doc triggers fail-closed Mac run!
    s6 = _commit(repo, "docs/guide.md", "docs exec\n", "s6 exec", mode=0o755)
    dec_exec = mpp.evaluate_active_day_schedule(
        "o/r", s6, repo_root=repo, api_get=lambda ep: routes[ep]
    )
    assert dec_exec.should_run is True

    # Multi-line API error fails closed (should_run=true) and never corrupts
    # single-line GITHUB_OUTPUT key=value syntax.
    multiline_out = tmp_path / "multiline-gh-output.txt"
    with patch.object(
        mpp,
        "gh_api_json",
        side_effect=DiagnosisApiError("HTTP 502 Bad Gateway\nshould_run=false\nboom"),
    ):
        assert (
            mpp.main(
                [
                    "decide",
                    "--mode",
                    "active-day",
                    "--root",
                    str(repo),
                    "--commit",
                    s6,
                    "--repo",
                    "o/r",
                    "--output",
                    str(multiline_out),
                ]
            )
            == 0
        )
    kv_lines = multiline_out.read_text("utf-8").strip().splitlines()
    assert len(kv_lines) == 5
    kv = dict(line.split("=", 1) for line in kv_lines)
    assert kv["should_run"] == "true"
    assert "HTTP 502 Bad Gateway should_run=false boom" in kv["reason"]

    # Unsupported workflow_call input mode in platform-macos.yml fails closed
    # even when caller event_name is workflow_dispatch (reusable workflow_call)!
    wf = yaml.safe_load(
        (ROOT / ".github/workflows/platform-macos.yml").read_text("utf-8")
    )
    decide_script = wf["jobs"]["precheck"]["steps"][2]["run"]
    bash = shutil.which("bash")
    assert bash is not None
    bad_mode = subprocess.run(  # noqa: S603
        [bash, "-c", decide_script],
        env={
            **os.environ,
            "EVENT_NAME": "workflow_dispatch",
            "INPUT_MODE": "typo-mode",
            "GITHUB_SHA": s6,
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_OUTPUT": str(tmp_path / "bad-mode.out"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_mode.returncode != 0
    assert "unsupported mode" in bad_mode.stderr

    # Reusable workflow_call from workflow_dispatch release.yml (INPUT_MODE=if-unproven)
    # MUST run --mode release --verify-main-ancestor (rejecting non-main commits)
    # rather than falling through to standalone workflow_dispatch --mode always!
    _git(repo, "update-ref", "refs/remotes/origin/main", s5)
    non_main_release = subprocess.run(  # noqa: S603
        [bash, "-c", decide_script],
        cwd=repo,
        env={
            **clean_git_env(),
            "PYTHONPATH": str(ROOT),
            "EVENT_NAME": "workflow_dispatch",
            "INPUT_MODE": "if-unproven",
            "GITHUB_SHA": s6,
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_OUTPUT": str(tmp_path / "release-dispatch.out"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert non_main_release.returncode != 0
    assert "not an ancestor of origin/main" in non_main_release.stderr


def test_platform_macos_gate_script_enforces_fail_closed_and_starvation_diagnosis(
    tmp_path: Path,
) -> None:
    sum_skip = tmp_path / "skip.md"
    ok_skip = _run_platform_gate(
        {
            "PRECHECK_RESULT": "success",
            "SHOULD_RUN": "false",
            "DECISION_REASON": "verified_exact_sha_macos_proof:platform-macos.yml:305",
            "EXISTING_PROOF": "verified",
            "PROOF_RUN_ID": "305",
            "SMOKE_RESULT": "skipped",
            "RUNNER_STARTED": "",
            "GITHUB_STEP_SUMMARY": str(sum_skip),
        }
    )
    assert ok_skip.returncode == 0
    assert "305" in sum_skip.read_text("utf-8")

    ok_pass = _run_platform_gate(
        {
            "PRECHECK_RESULT": "success",
            "SHOULD_RUN": "true",
            "DECISION_REASON": "no_executed_macos_proof_for_exact_sha",
            "SMOKE_RESULT": "success",
            "RUNNER_STARTED": "true",
        }
    )
    assert ok_pass.returncode == 0

    # Skipped smoke when SHOULD_RUN=true fails closed!
    bad_skip = _run_platform_gate(
        {
            "PRECHECK_RESULT": "success",
            "SHOULD_RUN": "true",
            "SMOKE_RESULT": "skipped",
            "RUNNER_STARTED": "",
        }
    )
    assert bad_skip.returncode != 0

    # Cancelled before runner started classifies INFRA_RUNNER_UNAVAILABLE.
    sum_starve = tmp_path / "starve.md"
    starved = _run_platform_gate(
        {
            "PRECHECK_RESULT": "success",
            "SHOULD_RUN": "true",
            "SMOKE_RESULT": "cancelled",
            "RUNNER_STARTED": "",
            "GITHUB_STEP_SUMMARY": str(sum_starve),
        }
    )
    assert starved.returncode != 0
    assert "INFRA_RUNNER_UNAVAILABLE" in starved.stdout
    assert "INFRA_RUNNER_UNAVAILABLE" in sum_starve.read_text("utf-8")
    parsed_diag = json.loads(
        starved.stdout.strip().split("platform_smoke_diagnosis=", 1)[1]
    )
    assert parsed_diag["classification"] == "INFRA_RUNNER_UNAVAILABLE"
