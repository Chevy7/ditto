"""Unit tests and workflow policy checks for weekly shard_durations refresh."""

from __future__ import annotations

import io
import json
import math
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


def _make_shard_zip(
    *,
    index: int,
    count: int,
    commit: str = "c" * 40,
    status: str = "passed",
    junit_files: dict[str, str] | None = None,
) -> bytes:
    manifest = json.dumps(
        {
            "commit": commit,
            "index": index,
            "count": count,
            "status": status,
        }
    )
    default_junit = (
        '<testsuites><testsuite tests="1" errors="0" failures="0">'
        '<testcase classname="pkg.tests.test_demo" name="test_ok" time="1.5"/>'
        "</testsuite></testsuites>"
    )
    files = {
        f"shard-{index}.json": manifest,
        **(
            junit_files
            if junit_files is not None
            else {f"junit-{index}-False.xml": default_junit}
        ),
    }
    return _make_artifact_zip(files)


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
    assert isinstance(report.top_drifted_files[0], refresh.FileDurationDrift)
    assert report.top_drifted_files[0].file == "packages/a/tests/test_slow.py"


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


@pytest.mark.parametrize(
    "kwargs",
    [
        {"drift_threshold": 0.0},
        {"drift_threshold": -0.1},
        {"drift_threshold": math.nan},
        {"drift_threshold": math.inf},
        {"count_threshold": 0},
        {"count_threshold": -5},
        {"min_file_seconds": 0.0},
        {"min_file_seconds": math.nan},
    ],
)
def test_compute_drift_report_rejects_invalid_numeric_bounds(
    kwargs: dict[str, Any],
) -> None:
    with pytest.raises(refresh.ShardRefreshError):
        refresh.compute_drift_report(
            {"packages/a/tests/test_one.py": 1.0},
            {"packages/a/tests/test_one.py": 1.5},
            **kwargs,
        )


def test_compute_drift_report_rejects_non_finite_or_negative_durations() -> None:
    with pytest.raises(refresh.ShardRefreshError, match="invalid duration"):
        refresh.compute_drift_report(
            {"packages/a/tests/test_one.py": math.nan},
            {"packages/a/tests/test_one.py": 1.0},
        )
    with pytest.raises(refresh.ShardRefreshError, match="invalid duration"):
        refresh.compute_drift_report(
            {"packages/a/tests/test_one.py": 1.0},
            {"packages/a/tests/test_one.py": -0.5},
        )


def test_extract_junit_blocks_zip_slip_and_disambiguates_duplicate_names(
    tmp_path: Path,
) -> None:
    payload = _make_artifact_zip(
        {
            "junit-0-False.xml": "<testsuites id='root'/>",
            "nested/junit-0-True.xml": "<testsuites id='true'/>",
            "nested/junit-0-False.xml": "<testsuites id='dup'/>",
            "../../evil.xml": "<evil/>",
            "shard-0.json": "{}",
        }
    )
    extracted = refresh.extract_junit_files(payload, tmp_path, shard_index=0)
    names = [path.name for path in extracted]
    assert names == [
        "shard0-dup1-junit-0-False.xml",
        "shard0-junit-0-False.xml",
        "shard0-junit-0-True.xml",
    ]
    assert len(set(extracted)) == 3
    assert (tmp_path / "shard0-junit-0-False.xml").read_text(encoding="utf-8") == (
        "<testsuites id='root'/>"
    )
    assert (tmp_path / "shard0-dup1-junit-0-False.xml").read_text(
        encoding="utf-8"
    ) == "<testsuites id='dup'/>"
    assert not (tmp_path.parent / "evil.xml").exists()


def test_extract_junit_enforces_streaming_member_and_archive_size_caps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Streaming loop rejects actual read bytes exceeding _MAX_MEMBER_BYTES
    # even when ZipInfo.file_size claims a tiny header size.
    tiny_payload = _make_artifact_zip({"junit-0-False.xml": "<ok/>"})
    monkeypatch.setattr(refresh, "_MAX_MEMBER_BYTES", 512)
    monkeypatch.setattr(refresh, "_ZIP_CHUNK_BYTES", 128)
    monkeypatch.setattr(
        zipfile.ZipFile,
        "open",
        lambda _self, _info, _mode="r": io.BytesIO(b"x" * 2048),
    )
    with pytest.raises(refresh.ShardRefreshError, match="member exceeds size cap"):
        refresh.extract_junit_files(tiny_payload, tmp_path, shard_index=0)


def test_extract_junit_enforces_cumulative_archive_size_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _make_artifact_zip(
        {
            "junit-0-False.xml": "a" * 300,
            "junit-0-True.xml": "b" * 300,
            "nested/junit-0-False.xml": "c" * 300,
        }
    )
    monkeypatch.setattr(refresh, "_MAX_MEMBER_BYTES", 512)
    monkeypatch.setattr(refresh, "_MAX_ARCHIVE_BYTES", 700)
    with pytest.raises(refresh.ShardRefreshError, match="archive exceeds size cap"):
        refresh.extract_junit_files(payload, tmp_path, shard_index=0)


def test_complete_shard_artifacts_rejects_extra_shards_and_picks_newest_rerun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A pre-3D 10-shard run exposes shards 0..9 when 6 shards are expected -> reject!
    monkeypatch.setattr(
        refresh,
        "_gh_json",
        lambda _ep: {
            "artifacts": [
                {"id": 100 + i, "name": f"backend-shard-{i}-777", "expired": False}
                for i in range(10)
            ]
        },
    )
    assert refresh._complete_shard_artifacts("o/r", 777, 6) is None

    # Partially expired extra shard (index >= shard_count with expired=True) must
    # still reject the run as a mismatched topology rather than returning shards 0..5.
    monkeypatch.setattr(
        refresh,
        "_gh_json",
        lambda _ep: {
            "artifacts": [
                {"id": 200 + i, "name": f"backend-shard-{i}-778", "expired": False}
                for i in range(6)
            ]
            + [{"id": 206, "name": "backend-shard-6-778", "expired": True}]
        },
    )
    assert refresh._complete_shard_artifacts("o/r", 778, 6) is None

    # GitHub returns artifacts newest-first; rerun attempt uploaded higher IDs first
    # and older failed attempt has lower IDs later in the list -> keep max(id)!
    monkeypatch.setattr(
        refresh,
        "_gh_json",
        lambda _ep: {
            "artifacts": [
                {"id": 502, "name": "backend-shard-1-888", "expired": False},
                {"id": 501, "name": "backend-shard-0-888", "expired": False},
                {"id": 402, "name": "backend-shard-1-888", "expired": False},
                {"id": 401, "name": "backend-shard-0-888", "expired": False},
            ]
        },
    )
    assert refresh._complete_shard_artifacts("o/r", 888, 2) == {0: 501, 1: 502}

    with pytest.raises(refresh.ShardRefreshError, match="shard_count"):
        refresh._complete_shard_artifacts("o/r", 888, 0)


def test_collect_junit_prefers_fresher_merged_pr_over_stale_main_and_blocks_forks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zip0 = _make_shard_zip(index=0, count=2, commit="a" * 40)
    zip1 = _make_shard_zip(index=1, count=2, commit="a" * 40)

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
                # Fork PR run whose head branch is "main": must be ignored.
                {
                    "id": 999,
                    "head_sha": "f" * 40,
                    "event": "pull_request",
                    "head_branch": "main",
                    "head_repository": {"full_name": "fork/r"},
                    "conclusion": "success",
                    "created_at": "2026-12-13T12:00:00Z",
                },
                # Stale full main run from 10 days ago (listed out of order).
                {
                    "id": 50,
                    "head_sha": "s" * 40,
                    "event": "push",
                    "head_branch": "main",
                    "head_repository": {"full_name": "o/r"},
                    "conclusion": "success",
                    "created_at": "2026-12-03T10:00:00Z",
                },
                # Newest main push hit MAIN_EVIDENCE fast path (no shard artifacts).
                {
                    "id": 100,
                    "head_sha": "m" * 40,
                    "event": "push",
                    "head_branch": "main",
                    "head_repository": {"full_name": "o/r"},
                    "conclusion": "success",
                    "created_at": "2026-12-13T10:05:00Z",
                },
            ]
        },
        "repos/o/r/actions/runs/100/artifacts?per_page=100": {
            "artifacts": [{"id": 1, "name": "tested-commit-100", "expired": False}]
        },
        "repos/o/r/actions/runs/50/artifacts?per_page=100": {
            "artifacts": [
                {"id": 51, "name": "backend-shard-0-50", "expired": False},
                {"id": 52, "name": "backend-shard-1-50", "expired": False},
            ]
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
                {
                    "id": 200,
                    "head_sha": "a" * 40,
                    "event": "pull_request",
                    "conclusion": "success",
                    "created_at": "2026-12-13T09:50:00Z",
                },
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


def test_collect_junit_prefers_newer_pr_over_sole_main_and_matches_repo_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Case-insensitive head_repository.full_name must qualify main runs.
    assert refresh._is_qualifying_main_run(
        {
            "id": 42,
            "head_sha": "a" * 40,
            "event": "push",
            "head_branch": "main",
            "head_repository": {"full_name": "Chevy7/Ditto"},
            "conclusion": "success",
        },
        repo="chevy7/ditto",
    )

    # 2. When status=success returns only an older full main run (e.g. newest main
    # push is still in progress or failed), a newer merged PR run must still win.
    zip0 = _make_shard_zip(index=0, count=1, commit="a" * 40)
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
                {
                    "id": 50,
                    "head_sha": "s" * 40,
                    "event": "push",
                    "head_branch": "main",
                    "head_repository": {"full_name": "O/R"},
                    "conclusion": "success",
                    "created_at": "2026-12-03T10:00:00Z",
                }
            ]
        },
        "repos/o/r/actions/runs/50/artifacts?per_page=100": {
            "artifacts": [{"id": 51, "name": "backend-shard-0-50", "expired": False}]
        },
        pulls_ep: [
            {
                "number": 101,
                "merged_at": "2026-12-13T10:00:00Z",
                "merge_commit_sha": "m" * 40,
                "head": {"sha": "a" * 40},
            }
        ],
        pr_runs_ep: {
            "workflow_runs": [
                {
                    "id": 200,
                    "head_sha": "a" * 40,
                    "event": "pull_request",
                    "conclusion": "success",
                    "created_at": "2026-12-13T09:50:00Z",
                }
            ]
        },
        "repos/o/r/actions/runs/200/artifacts?per_page=100": {
            "artifacts": [{"id": 201, "name": "backend-shard-0-200", "expired": False}]
        },
    }
    monkeypatch.setattr(refresh, "_gh_json", lambda endpoint: responses[endpoint])
    monkeypatch.setattr(refresh, "_gh_bytes", lambda _endpoint: zip0)

    source = refresh.collect_junit_from_github(
        repo="o/r",
        shard_count=1,
        dest_dir=tmp_path,
    )
    assert source is not None
    assert source.run_id == 200
    assert source.origin == "merged-pr#101"


def test_collect_junit_from_github_explicit_run_id_enforces_success_and_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Failed explicit run must be rejected even if all shard artifacts exist.
    monkeypatch.setattr(
        refresh,
        "_gh_json",
        lambda _ep: {
            "head_sha": "b" * 40,
            "status": "completed",
            "conclusion": "failure",
        },
    )
    with pytest.raises(refresh.ShardRefreshError, match="not a completed successful"):
        refresh.collect_junit_from_github(
            repo="o/r",
            shard_count=6,
            dest_dir=tmp_path,
            run_id=555,
        )

    # Incomplete shard set on successful explicit run must fail closed.
    monkeypatch.setattr(
        refresh,
        "_gh_json",
        lambda endpoint: (
            {
                "head_sha": "b" * 40,
                "status": "completed",
                "conclusion": "success",
            }
            if endpoint.endswith("/runs/555")
            else {"artifacts": [{"id": 1, "name": "backend-shard-0-555"}]}
        ),
    )
    with pytest.raises(refresh.ShardRefreshError, match="exact 6-shard"):
        refresh.collect_junit_from_github(
            repo="o/r",
            shard_count=6,
            dest_dir=tmp_path,
            run_id=555,
        )

    # Shard zip containing failed shard-0.json must fail closed during download.
    bad_zip = _make_shard_zip(index=0, count=1, status="failed")
    monkeypatch.setattr(
        refresh,
        "_gh_json",
        lambda endpoint: (
            {
                "head_sha": "b" * 40,
                "status": "completed",
                "conclusion": "success",
            }
            if endpoint.endswith("/runs/556")
            else {
                "artifacts": [
                    {"id": 91, "name": "backend-shard-0-556", "expired": False}
                ]
            }
        ),
    )
    monkeypatch.setattr(refresh, "_gh_bytes", lambda _ep: bad_zip)
    with pytest.raises(refresh.ShardRefreshError, match="manifest failed validation"):
        refresh.collect_junit_from_github(
            repo="o/r",
            shard_count=1,
            dest_dir=tmp_path,
            run_id=556,
        )

    with pytest.raises(refresh.ShardRefreshError, match="run_id"):
        refresh.collect_junit_from_github(
            repo="o/r",
            shard_count=6,
            dest_dir=tmp_path,
            run_id=0,
        )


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


def test_run_refresh_stages_atomically_and_clears_stale_outputs_on_no_source_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "out"
    manifest = tmp_path / "shard_durations.json"
    manifest.write_text('{"packages/a/test_x.py": 1.0}\n', encoding="utf-8")

    # Failure during refresh_durations must leave output_dir untouched.
    with pytest.raises(Exception, match="no junit evidence"):
        refresh.run_refresh(
            refresh.RefreshConfig(
                repo_root=tmp_path,
                manifest_path=manifest,
                output_dir=out_dir,
                junit_globs=(str(tmp_path / "missing-*.xml"),),
            )
        )
    assert not (out_dir / "shard_durations.json").exists()

    # Reused output_dir with stale candidate/patch gets cleaned on no_source_run.
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "shard_durations.json").write_text('{"stale": 1.0}\n', encoding="utf-8")
    (out_dir / "shard-durations.patch").write_text("stale patch\n", encoding="utf-8")
    monkeypatch.setattr(refresh, "collect_junit_from_github", lambda **_kwargs: None)
    result = refresh.run_refresh(
        refresh.RefreshConfig(
            repo_root=tmp_path,
            manifest_path=manifest,
            output_dir=out_dir,
            from_github=True,
            repo="o/r",
            shard_count=6,
        )
    )
    assert result.status == "no_source_run"
    assert result.report is None
    assert not (out_dir / "shard_durations.json").exists()
    assert not (out_dir / "shard-durations.patch").exists()
    assert "no_source_run" in (out_dir / "drift-summary.md").read_text(encoding="utf-8")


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
            if "upload-artifact@" in str(step.get("uses", "")):
                assert "always()" not in str(step.get("if", ""))
