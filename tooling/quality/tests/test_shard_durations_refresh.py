"""Unit tests and workflow policy checks for weekly shard_durations refresh."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from tooling.quality import shard_durations_refresh as refresh

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_artifact_zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_compute_drift_report_detects_missing_dead_and_duration_drift() -> None:
    old = {
        "packages/a/tests/test_fast.py": 1.0,
        "packages/a/tests/test_slow.py": 10.0,
        "packages/a/tests/test_deleted.py": 4.0,
    }
    new = {
        "packages/a/tests/test_fast.py": 1.05,
        "packages/a/tests/test_slow.py": 18.0,
        "packages/a/tests/test_added.py": 3.5,
    }
    report = refresh.compute_drift_report(
        old,
        new,
        drift_threshold=0.20,
        count_threshold=10,
    )
    assert report.old_file_count == 3
    assert report.new_file_count == 3
    assert report.added_files == ("packages/a/tests/test_added.py",)
    assert report.removed_files == ("packages/a/tests/test_deleted.py",)
    assert report.total_seconds_old == pytest.approx(15.0)
    assert report.total_seconds_new == pytest.approx(22.55)
    assert report.total_relative_drift == pytest.approx(0.5033, abs=1e-4)
    assert report.drift_exceeded is True
    assert any("total duration drifted" in reason for reason in report.drift_reasons)
    assert report.top_drifted_files[0]["file"] == "packages/a/tests/test_slow.py"


def test_compute_drift_report_stays_quiet_within_thresholds() -> None:
    old = {
        "packages/a/tests/test_one.py": 5.0,
        "packages/a/tests/test_two.py": 5.0,
    }
    new = {
        "packages/a/tests/test_one.py": 5.2,
        "packages/a/tests/test_two.py": 4.9,
    }
    report = refresh.compute_drift_report(
        old,
        new,
        drift_threshold=0.20,
        count_threshold=10,
    )
    assert report.drift_exceeded is False
    assert report.drift_reasons == ()


def test_compute_drift_report_triggers_on_added_or_removed_count_threshold() -> None:
    old = {f"packages/a/tests/test_{i}.py": 1.0 for i in range(20)}
    new = {
        **old,
        **{f"packages/a/tests/test_new_{i}.py": 0.1 for i in range(10)},
    }
    report = refresh.compute_drift_report(
        old,
        new,
        drift_threshold=0.50,
        count_threshold=10,
    )
    assert report.drift_exceeded is True
    assert any("new test files" in reason for reason in report.drift_reasons)


def test_extract_junit_from_zip_ignores_non_junit_and_blocks_zip_slip(
    tmp_path: Path,
) -> None:
    payload = _make_artifact_zip(
        {
            "junit-0-False.xml": "<testsuites/>",
            "nested/junit-0-True.xml": "<testsuites/>",
            "../../evil.xml": "<evil/>",
            "shard-0.json": "{}",
        }
    )
    extracted = refresh.extract_junit_files(payload, tmp_path, shard_index=0)
    names = sorted(path.name for path in extracted)
    assert names == ["shard0-junit-0-False.xml", "shard0-junit-0-True.xml"]
    assert not (tmp_path.parent / "evil.xml").exists()


def test_collect_junit_from_github_prefers_main_run_and_falls_back_to_merged_pr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    junit_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0">'
        '<testcase classname="pkg.tests.test_demo" name="test_ok" time="1.5"/>'
        "</testsuite></testsuites>"
    )
    zip0 = _make_artifact_zip({"junit-0-False.xml": junit_xml})
    zip1 = _make_artifact_zip({"junit-1-False.xml": junit_xml})

    # Main run 100 skipped backend-shards (MAIN_EVIDENCE hit); merged PR head abc
    # has successful ci.yml run 200 with complete 2-shard artifacts.
    main_runs_ep = (
        "repos/o/r/actions/workflows/ci.yml/runs?branch=main&status=success&per_page=30"
    )
    pulls_ep = (
        "repos/o/r/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=20"
    )
    pr_runs_ep = (
        f"repos/o/r/actions/workflows/ci.yml/runs"
        f"?head_sha={'a' * 40}&event=pull_request&status=success&per_page=10"
    )
    responses: dict[str, Any] = {
        main_runs_ep: {
            "workflow_runs": [
                {"id": 100, "head_sha": "m" * 40, "event": "push"},
            ]
        },
        "repos/o/r/actions/runs/100/artifacts?per_page=100": {
            "artifacts": [{"id": 1, "name": "tested-commit-100", "expired": False}]
        },
        pulls_ep: [
            {
                "number": 99,
                "merged_at": "2026-12-13T10:00:00Z",
                "merge_commit_sha": "m" * 40,
                "head": {"sha": "a" * 40},
            }
        ],
        pr_runs_ep: {
            "workflow_runs": [
                {"id": 200, "head_sha": "a" * 40, "event": "pull_request"},
            ]
        },
        "repos/o/r/actions/runs/200/artifacts?per_page=100": {
            "artifacts": [
                {"id": 201, "name": "backend-shard-0-200", "expired": False},
                {"id": 202, "name": "backend-shard-1-200", "expired": False},
            ]
        },
    }
    raw_responses = {
        "repos/o/r/actions/artifacts/201/zip": zip0,
        "repos/o/r/actions/artifacts/202/zip": zip1,
    }

    monkeypatch.setattr(refresh, "_gh_json", lambda endpoint: responses[endpoint])
    monkeypatch.setattr(refresh, "_gh_bytes", lambda endpoint: raw_responses[endpoint])

    source = refresh.collect_junit_from_github(
        repo="o/r",
        shard_count=2,
        dest_dir=tmp_path,
    )
    assert source is not None
    assert source.run_id == 200
    assert source.origin == "merged-pr#99"
    assert len(source.junit_files) == 2


def test_run_refresh_offline_produces_candidate_manifest_patch_and_summary(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    test_file = repo / "packages" / "demo" / "tests" / "test_sample.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_one():\n    pass\n", encoding="utf-8")

    manifest = repo / "tooling" / "quality" / "shard_durations.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "packages/demo/tests/test_deleted.py": 4.0,
                "packages/demo/tests/test_sample.py": 1.0,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    junit = tmp_path / "junit-0-False.xml"
    junit.write_text(
        '<testsuites><testsuite tests="1" errors="0" failures="0">'
        '<testcase classname="packages.demo.tests.test_sample" '
        'name="test_one" time="3.25"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )

    out_dir = tmp_path / "out"
    result = refresh.run_refresh(
        refresh.RefreshConfig(
            repo_root=repo,
            manifest_path=manifest,
            output_dir=out_dir,
            junit_globs=(str(junit),),
            drift_threshold=0.20,
            count_threshold=10,
        )
    )
    assert result.status == "refreshed"
    assert result.report is not None
    assert result.report.drift_exceeded is True
    # Original checked-in manifest is NOT mutated in place.
    assert "test_deleted.py" in manifest.read_text(encoding="utf-8")
    candidate = json.loads(
        (out_dir / "shard_durations.json").read_text(encoding="utf-8")
    )
    assert candidate == {"packages/demo/tests/test_sample.py": 3.25}
    patch_text = (out_dir / "shard-durations.patch").read_text(encoding="utf-8")
    assert "--- a/tooling/quality/shard_durations.json" in patch_text
    assert "+++ b/tooling/quality/shard_durations.json" in patch_text
    summary_text = (out_dir / "drift-summary.md").read_text(encoding="utf-8")
    assert "PR Recommendation" in summary_text


def test_run_refresh_handles_no_source_run_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(refresh, "collect_junit_from_github", lambda **_kwargs: None)
    out_dir = tmp_path / "out"
    result = refresh.run_refresh(
        refresh.RefreshConfig(
            repo_root=tmp_path,
            manifest_path=tmp_path / "shard_durations.json",
            output_dir=out_dir,
            from_github=True,
            repo="o/r",
            shard_count=6,
        )
    )
    assert result.status == "no_source_run"
    assert result.report is None
    assert "no_source_run" in (out_dir / "drift-summary.md").read_text(encoding="utf-8")


def test_collect_junit_from_github_explicit_run_id_fails_closed_if_incomplete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        refresh,
        "_gh_json",
        lambda endpoint: (
            {"head_sha": "b" * 40}
            if endpoint.endswith("/runs/555")
            else {"artifacts": [{"id": 1, "name": "backend-shard-0-555"}]}
        ),
    )
    with pytest.raises(refresh.ShardRefreshError, match="does not expose all 6"):
        refresh.collect_junit_from_github(
            repo="o/r",
            shard_count=6,
            dest_dir=tmp_path,
            run_id=555,
        )


def test_shard_durations_refresh_workflow_respects_policy_invariants() -> None:
    workflow_path = REPO_ROOT / ".github" / "workflows" / "shard-durations-refresh.yml"
    assert workflow_path.is_file()
    raw = workflow_path.read_text(encoding="utf-8")
    doc = yaml.safe_load(raw)
    if True in doc and "on" not in doc:
        doc["on"] = doc.pop(True)

    ci_doc = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    ci_shard_count = len(
        ci_doc["jobs"]["backend-shards"]["strategy"]["matrix"]["index"]
    )
    assert f"--shard-count {ci_shard_count}" in raw

    assert doc["permissions"] == {"contents": "read"}
    assert "schedule" in doc["on"]
    assert "workflow_dispatch" in doc["on"]
    assert doc["concurrency"]["cancel-in-progress"] is False
    assert "DEEP_LAYER_MERGE_FREEZE" not in raw
    for job in doc["jobs"].values():
        assert job["permissions"].get("contents") == "read"
        assert "write" not in job["permissions"].values()
        for step in job.get("steps", []):
            assert "${{ inputs." not in str(step.get("run", ""))
