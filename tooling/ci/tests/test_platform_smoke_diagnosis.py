"""Tests for macOS platform-smoke runner starvation vs test failure classification."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tooling.ci import platform_smoke_diagnosis as psd


def test_classify_platform_smoke_job_starvation_real_failure_and_malformed() -> None:
    starved = psd.classify_platform_smoke_job(
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "cancelled",
            "runner_id": 0,
            "runner_name": "",
            "steps": [],
        }
    )
    assert starved.classification == psd.INFRA_RUNNER_UNAVAILABLE
    assert starved.steps_executed == 0
    assert starved.eligible_for_redispatch is True

    # Runner acquired and aborted before step 1 -> NOT runner unavailable.
    setup_cancel = psd.classify_platform_smoke_job(
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "cancelled",
            "runner_id": 42,
            "runner_name": "GitHub Actions 42",
            "steps": [],
        }
    )
    assert setup_cancel.classification == psd.TEST_OR_ENV_FAILURE
    assert setup_cancel.eligible_for_redispatch is False

    # Missing or None steps list must fail closed (never eligible for redispatch).
    for malformed in (
        {"name": "Platform smoke (macos-arm64)", "conclusion": "cancelled"},
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "cancelled",
            "steps": None,
        },
    ):
        diag = psd.classify_platform_smoke_job(malformed)
        assert diag.classification == psd.UNKNOWN
        assert diag.eligible_for_redispatch is False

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

    passed = psd.classify_platform_smoke_job(
        {
            "name": "Platform smoke (macos-arm64)",
            "conclusion": "success",
            "steps": [{"name": "Set up job", "conclusion": "success"}],
        }
    )
    assert passed.classification == psd.PASSED
    assert passed.steps_executed == 1
    assert passed.eligible_for_redispatch is False

    # Success with 0 steps or missing steps list must fail closed as UNKNOWN!
    for empty_success in (
        {"name": "Platform smoke (macos-arm64)", "conclusion": "success", "steps": []},
        {"name": "Platform smoke (macos-arm64)", "conclusion": "success"},
    ):
        assert (
            psd.classify_platform_smoke_job(empty_success).classification == psd.UNKNOWN
        )

    skipped = psd.classify_platform_smoke_job(
        {"name": "Platform smoke (macos-arm64)", "conclusion": "skipped", "steps": []}
    )
    assert skipped.classification == psd.SKIPPED
    assert skipped.eligible_for_redispatch is False

    # Zero-permission gate hint helper matches expected outcomes.
    assert psd.classify_gate_job_result("success", runner_started=True) == psd.PASSED
    assert psd.classify_gate_job_result("skipped", runner_started=False) == psd.SKIPPED
    assert (
        psd.classify_gate_job_result("cancelled", runner_started=False)
        == psd.INFRA_RUNNER_UNAVAILABLE
    )
    assert (
        psd.classify_gate_job_result("cancelled", runner_started=True)
        == psd.TEST_OR_ENV_FAILURE
    )
    assert (
        psd.classify_gate_job_result("failure", runner_started=False)
        == psd.TEST_OR_ENV_FAILURE
    )


def test_evaluate_redispatch_eligibility_guards_provenance_completion_and_bounds() -> (
    None
):
    main_run = {
        "id": 1001,
        "event": "push",
        "status": "completed",
        "conclusion": "failure",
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
    # PR runs on same SHA do not consume main redispatch budget.
    pr_sibling = {
        "id": 900,
        "event": "pull_request",
        "head_branch": "codex/feat",
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 2,
    }
    ok, diag, attempts, _ = psd.evaluate_redispatch_eligibility(
        main_run, starved_jobs, sha_runs=[pr_sibling, main_run], max_attempts=2
    )
    assert ok is True
    assert diag.classification == psd.INFRA_RUNNER_UNAVAILABLE
    assert attempts == 1

    # Already-green main run on same SHA blocks redispatch (release provenance).
    green_sibling = {
        "id": 1002,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 1,
    }
    ok_green, _, _, reason_green = psd.evaluate_redispatch_eligibility(
        main_run, starved_jobs, sha_runs=[main_run, green_sibling], max_attempts=2
    )
    assert ok_green is False
    assert "passed" in reason_green

    # B3: routine green main push Deep CI run (where Platform smoke was skipped)
    # and skipped-smoke platform-macos.yml schedule run do NOT block redispatch
    # or consume macOS attempt budget!
    sched_starved = {**main_run, "id": 1010, "event": "schedule"}
    green_push_no_mac = {
        "id": 1009,
        "name": "Deep CI",
        "event": "push",
        "head_branch": "main",
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 1,
    }
    skipped_sched_sibling = {
        "id": 1008,
        "name": "macOS Platform",
        "event": "schedule",
        "head_branch": "main",
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 1,
    }
    ok_after_skip, _, attempts_after_skip, _ = psd.evaluate_redispatch_eligibility(
        sched_starved,
        starved_jobs,
        sha_runs=[green_push_no_mac, skipped_sched_sibling, sched_starved],
        max_attempts=2,
        sibling_jobs_lookup=lambda _rid: [
            {
                "name": "Platform smoke (macos-arm64)",
                "conclusion": "skipped",
                "steps": [],
            }
        ],
    )
    assert ok_after_skip is True
    assert attempts_after_skip == 1

    # Active in-progress main run on same SHA blocks duplicate redispatch,
    # INCLUDING when sibling_jobs_lookup is used and precheck is still running
    # (so Platform smoke has not materialized in /jobs yet)!
    active_sibling = {
        "id": 1003,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "status": "in_progress",
        "conclusion": None,
        "run_attempt": 1,
    }
    ok_act, _, _, reason_act = psd.evaluate_redispatch_eligibility(
        main_run,
        starved_jobs,
        sha_runs=[main_run, active_sibling],
        max_attempts=2,
        sibling_jobs_lookup=lambda _rid: [
            {
                "name": "Select macOS platform execution",
                "status": "in_progress",
                "conclusion": None,
            }
        ],
    )
    assert ok_act is False
    assert "active" in reason_act

    # Malformed sibling /jobs payload fails closed via _extract_jobs_list.
    with pytest.raises(psd.DiagnosisApiError, match="malformed jobs payload"):
        psd._extract_jobs_list({"unexpected": "shape"})
    ok_err, _, _, reason_err = psd.evaluate_redispatch_eligibility(
        main_run,
        starved_jobs,
        sha_runs=[main_run, green_sibling],
        max_attempts=2,
        sibling_jobs_lookup=lambda _rid: psd._extract_jobs_list({}),
    )
    assert ok_err is False
    assert "fail-closed" in reason_err

    # Summed run_attempt across main runs enforces bound (2 + 1 == 3 >= max_total=3).
    prior_retried = {**main_run, "id": 1000, "run_attempt": 2}
    bounded, _, sum_attempts, _ = psd.evaluate_redispatch_eligibility(
        main_run, starved_jobs, sha_runs=[prior_retried, main_run], max_attempts=2
    )
    assert bounded is False
    assert sum_attempts == 3

    # Incomplete run or in-progress sibling job blocks redispatch.
    in_prog_run = {**main_run, "status": "in_progress"}
    assert (
        psd.evaluate_redispatch_eligibility(
            in_prog_run, starved_jobs, sha_runs=[in_prog_run]
        )[0]
        is False
    )
    running_sibling_jobs = [
        *starved_jobs,
        {"name": "Supervised backend-Web system test", "conclusion": None, "steps": []},
    ]
    assert (
        psd.evaluate_redispatch_eligibility(
            main_run, running_sibling_jobs, sha_runs=[main_run]
        )[0]
        is False
    )

    # Empty head_sha fails closed.
    no_sha = {**main_run, "head_sha": ""}
    assert (
        psd.evaluate_redispatch_eligibility(no_sha, starved_jobs, sha_runs=[no_sha])[0]
        is False
    )

    # Non-main branch or PR event never auto-redispatches.
    pr_run = {**main_run, "event": "pull_request", "head_branch": "codex/feat"}
    assert (
        psd.evaluate_redispatch_eligibility(pr_run, starved_jobs, sha_runs=[pr_run])[0]
        is False
    )

    # Other failing deep job blocks redispatch even if macOS also starved.
    mixed_jobs = [
        *starved_jobs,
        {
            "name": "Supervised backend-Web system test",
            "conclusion": "failure",
            "steps": [{}],
        },
    ]
    assert (
        psd.evaluate_redispatch_eligibility(main_run, mixed_jobs, sha_runs=[main_run])[
            0
        ]
        is False
    )


def test_cli_inspect_run_and_bounded_redispatch(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run_doc = {
        "id": 51619989355,
        "event": "push",
        "status": "completed",
        "conclusion": "failure",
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
    runs_doc = {"workflow_runs": [run_doc]}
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
    assert payload["total_main_attempts"] == 1
    assert payload["redispatched"] is True
    assert posted == ["repos/Chevy7/ditto/actions/runs/51619989355/rerun-failed-jobs"]
    assert json.loads(out_file.read_text("utf-8")) == payload
