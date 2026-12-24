"""Tests for macOS platform-smoke runner starvation vs test failure classification."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tooling.ci import platform_smoke_diagnosis as psd


def test_classify_platform_smoke_job_distinguishes_starvation_from_real_failure() -> (
    None
):
    starved = psd.classify_platform_smoke_job(
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "cancelled",
            "steps": [],
        }
    )
    assert starved.classification == psd.INFRA_RUNNER_UNAVAILABLE
    assert starved.steps_executed == 0
    assert starved.eligible_for_redispatch is True

    webkit_fail = psd.classify_platform_smoke_job(
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "failure",
            "steps": [
                {"name": "Set up job", "conclusion": "success"},
                {"name": "macOS WebKit smoke", "conclusion": "failure"},
            ],
        }
    )
    assert webkit_fail.classification == psd.TEST_OR_ENV_FAILURE
    assert webkit_fail.steps_executed == 2
    assert webkit_fail.eligible_for_redispatch is False

    cancelled_mid_run = psd.classify_platform_smoke_job(
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "cancelled",
            "steps": [{"name": "Set up job", "conclusion": "success"}],
        }
    )
    assert cancelled_mid_run.classification == psd.TEST_OR_ENV_FAILURE
    assert cancelled_mid_run.steps_executed == 1
    assert cancelled_mid_run.eligible_for_redispatch is False

    passed = psd.classify_platform_smoke_job(
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "success",
            "steps": [{"name": "Set up job", "conclusion": "success"}],
        }
    )
    assert passed.classification == psd.PASSED
    assert passed.eligible_for_redispatch is False

    skipped = psd.classify_platform_smoke_job(
        {"name": "Platform smoke (macos-arm64)", "conclusion": "skipped", "steps": []}
    )
    assert skipped.classification == psd.SKIPPED
    assert skipped.eligible_for_redispatch is False


def test_classify_gate_state_matches_step_output_semantics() -> None:
    starved = psd.classify_platform_smoke_gate_state("cancelled", "")
    assert starved.classification == psd.INFRA_RUNNER_UNAVAILABLE
    assert starved.eligible_for_redispatch is True

    mid_cancel = psd.classify_platform_smoke_gate_state("cancelled", "true")
    assert mid_cancel.classification == psd.TEST_OR_ENV_FAILURE
    assert mid_cancel.eligible_for_redispatch is False

    failed = psd.classify_platform_smoke_gate_state("failure", "true")
    assert failed.classification == psd.TEST_OR_ENV_FAILURE
    assert failed.eligible_for_redispatch is False

    failed_no_out = psd.classify_platform_smoke_gate_state("failure", "")
    assert failed_no_out.classification == psd.TEST_OR_ENV_FAILURE
    assert failed_no_out.eligible_for_redispatch is False


def test_evaluate_redispatch_eligibility_enforces_main_isolation_and_bound() -> None:
    main_run = {
        "id": 1001,
        "event": "push",
        "head_branch": "main",
        "head_sha": "a" * 40,
        "run_attempt": 1,
    }
    starved_jobs = [
        {"name": "Repository policy (deep)", "conclusion": "success", "steps": [{}]},
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "cancelled",
            "steps": [],
        },
        {"name": "Deep CI gate", "conclusion": "failure", "steps": [{}]},
    ]
    ok, diag, _ = psd.evaluate_redispatch_eligibility(
        main_run, starved_jobs, existing_sha_runs=1, max_attempts=2
    )
    assert ok is True
    assert diag.classification == psd.INFRA_RUNNER_UNAVAILABLE

    # Bounded attempts: once existing runs >= max_attempts + 1, refuse further retries.
    bounded, _, reason = psd.evaluate_redispatch_eligibility(
        main_run, starved_jobs, existing_sha_runs=3, max_attempts=2
    )
    assert bounded is False
    assert "bound" in reason.lower() or "attempt" in reason.lower()

    # Non-main branch or PR event never auto-redispatches.
    pr_run = {**main_run, "event": "pull_request", "head_branch": "codex/feat"}
    pr_ok, _, _ = psd.evaluate_redispatch_eligibility(
        pr_run, starved_jobs, existing_sha_runs=1, max_attempts=2
    )
    assert pr_ok is False

    # Other failing deep job blocks redispatch even if macOS also starved.
    mixed_jobs = [
        *starved_jobs,
        {
            "name": "Supervised backend-Web system test",
            "conclusion": "failure",
            "steps": [{}],
        },
    ]
    mixed_ok, _, _ = psd.evaluate_redispatch_eligibility(
        main_run, mixed_jobs, existing_sha_runs=1, max_attempts=2
    )
    assert mixed_ok is False

    # Real failure (steps > 0) never eligible for redispatch.
    real_fail_jobs = [
        {"name": "Repository policy (deep)", "conclusion": "success", "steps": [{}]},
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "failure",
            "steps": [{"name": "macOS WebKit smoke", "conclusion": "failure"}],
        },
        {"name": "Deep CI gate", "conclusion": "failure", "steps": [{}]},
    ]
    fail_ok, fail_diag, _ = psd.evaluate_redispatch_eligibility(
        main_run, real_fail_jobs, existing_sha_runs=1, max_attempts=2
    )
    assert fail_ok is False
    assert fail_diag.classification == psd.TEST_OR_ENV_FAILURE


def test_cli_inspect_run_and_bounded_redispatch(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run_doc = {
        "id": 51619989355,
        "event": "push",
        "head_branch": "main",
        "head_sha": "7" * 40,
        "run_attempt": 1,
    }
    jobs_doc = {
        "jobs": [
            {
                "name": "Repository policy (deep)",
                "conclusion": "success",
                "steps": [{}],
            },
            {
                "name": "Platform smoke (macos-arm64)",
                "conclusion": "cancelled",
                "steps": [],
            },
            {"name": "Deep CI gate", "conclusion": "failure", "steps": [{}]},
        ]
    }
    runs_doc = {"workflow_runs": [{"id": 51619989355, "head_sha": "7" * 40}]}
    posted: list[str] = []

    def fake_gh(endpoint: str, *, method: str = "GET") -> object:
        if method == "POST":
            posted.append(endpoint)
            return {}
        if endpoint.endswith("/jobs?per_page=100"):
            return jobs_doc
        if "/workflows/deep-ci.yml/runs?" in endpoint:
            return runs_doc
        if endpoint.endswith("/actions/runs/51619989355"):
            return run_doc
        raise AssertionError(f"unexpected endpoint: {endpoint}")

    out_file = tmp_path / "diag.json"
    with patch.object(psd, "_gh_api", side_effect=fake_gh):
        rc = psd.main(
            [
                "inspect-run",
                "--run-id",
                "51619989355",
                "--repo",
                "Chevy7/ditto",
                "--redispatch",
                "--output",
                str(out_file),
            ]
        )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["classification"] == psd.INFRA_RUNNER_UNAVAILABLE
    assert payload["eligible_for_redispatch"] is True
    assert payload["redispatched"] is True
    assert posted == ["repos/Chevy7/ditto/actions/runs/51619989355/rerun-failed-jobs"]
    assert json.loads(out_file.read_text("utf-8")) == payload
