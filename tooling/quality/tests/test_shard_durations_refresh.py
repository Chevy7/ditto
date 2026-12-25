"""Tests for weekly read-only shard_durations.json drift and refresh tooling."""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml

from tooling.quality import shard_durations_refresh as sdr

_REPO = Path(__file__).resolve().parents[3]
_SHA = "a" * 40


def _junit_xml(cases: list[tuple[str, str, float]]) -> str:
    body = "".join(
        f'<testcase classname="{c}" name="{n}" time="{t}"/>' for c, n, t in cases
    )
    return (
        f'<testsuites><testsuite tests="{len(cases)}" errors="0" failures="0">'
        f"{body}</testsuite></testsuites>"
    )


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _shard_zip(
    idx: int,
    cases: list[tuple[str, str, float]],
    *,
    count: int = 2,
    sha: str = _SHA,
    status: str = "passed",
    extra: dict[str, bytes] | None = None,
) -> bytes:
    manifest = json.dumps(
        {"status": status, "index": idx, "count": count, "commit": sha}
    ).encode()
    return _zip_bytes(
        {
            f"shard-{idx}.json": manifest,
            f"junit-{idx}-False.xml": _junit_xml(cases).encode(),
            **(extra or {}),
        }
    )


def test_extract_junit_files_checks_provenance_zip_slip_and_size_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _ext(data: bytes, tag: str) -> list[Path]:
        return sdr.extract_junit_files(
            data, tmp_path / tag, shard_index=0, shard_count=2, expected_sha=_SHA
        )

    good = _shard_zip(0, [("pkg.tests.test_a", "test_1", 1.5)], count=2)
    assert [f.name for f in _ext(good, "ok")] == ["s0-junit-0-False.xml"]
    for tag, zbytes, pat in (
        ("bad", b"not-a-zip", "bad shard archive"),
        ("miss", _zip_bytes({"junit-0-False.xml": b"<testsuites/>"}), "missing"),
        ("st", _shard_zip(0, [], status="failed"), "provenance mismatch"),
        ("cnt", _shard_zip(0, [], count=3), "provenance mismatch"),
        ("sha", _shard_zip(0, [], sha="b" * 40), "provenance mismatch"),
        ("s1", _shard_zip(0, [], extra={"../escape.xml": b"x"}), "unsafe zip member"),
        ("s2", _shard_zip(0, [], extra={"/abs.xml": b"x"}), "unsafe zip member"),
    ):
        with pytest.raises(sdr.ShardRefreshError, match=pat):
            _ext(zbytes, tag)
    monkeypatch.setattr(sdr, "_MAX_MEMBER", 10)
    with pytest.raises(sdr.ShardRefreshError, match=r"unsafe zip member|size cap"):
        _ext(good, "cap")

    # Spoofed zip header claiming tiny size while streamed bytes exceed cap.
    monkeypatch.setattr(sdr, "_MAX_MEMBER", 512)
    monkeypatch.setattr(sdr, "_ZIP_CHUNK_BYTES", 128)
    monkeypatch.setattr(
        zipfile.ZipFile,
        "open",
        lambda _self, _info, _mode="r": io.BytesIO(b"x" * 2048),
    )
    with pytest.raises(sdr.ShardRefreshError, match="member exceeds size cap"):
        _ext(good, "spoof")


def test_gh_applies_explicit_timeout_and_wraps_timeout_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []

    def _fake_run(
        cmd: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        captured.append(kwargs)
        raise subprocess.TimeoutExpired(
            cmd, timeout=float(str(kwargs.get("timeout", 0)))
        )

    monkeypatch.setattr(sdr.shutil, "which", lambda _n: "/usr/bin/gh")
    monkeypatch.setattr(sdr.subprocess, "run", _fake_run)
    with pytest.raises(sdr.ShardRefreshError, match="timed out"):
        sdr._gh("repos/o/r/actions/runs", timeout=42)
    assert captured
    assert captured[0].get("timeout") == 42


def test_collect_junit_from_github_discovery_and_explicit_run_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s0 = _shard_zip(0, [("pkg.tests.test_a", "test_1", 1.0)], count=2)
    s1 = _shard_zip(1, [("pkg.tests.test_b", "test_2", 2.0)], count=2)

    def _run_e(rid: int, created_at: str = "2026-12-01T00:00:00Z") -> dict[str, object]:
        return {
            "id": rid,
            "head_sha": _SHA,
            "event": "push",
            "head_branch": "main",
            "created_at": created_at,
        }

    def _art(aid: int, s: int, rid: int) -> dict[str, object]:
        return {"id": aid, "name": f"backend-shard-{s}-{rid}", "expired": False}

    base = "repos/o/r/actions"
    pulls_ep = (
        "repos/o/r/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=20"
    )
    routes: dict[str, object] = {
        f"{base}/workflows/ci.yml/runs?branch=main&status=success&per_page=20": {
            "workflow_runs": [
                _run_e(100, "2026-12-10T00:00:00Z"),
                _run_e(99, "2026-12-05T00:00:00Z"),
            ]
        },
        pulls_ep: [],
        f"{base}/runs/100/artifacts?per_page=100": {"artifacts": [_art(1, 0, 100)]},
        f"{base}/runs/99/artifacts?per_page=100": {
            "artifacts": [_art(10, 0, 99), _art(11, 1, 99)]
        },
        f"{base}/runs/100": {"id": 100, "head_sha": _SHA, "conclusion": "success"},
        f"{base}/runs/77": {"id": 77, "head_sha": _SHA, "conclusion": "failure"},
    }
    zips = {f"{base}/artifacts/10/zip": s0, f"{base}/artifacts/11/zip": s1}
    monkeypatch.setattr(
        sdr,
        "_gh",
        lambda ep, **_kw: zips[ep] if ep in zips else json.dumps(routes[ep]).encode(),
    )

    assert sdr.collect_junit_from_github("o/r", tmp_path / "j", shard_count=2) == {
        "run_id": 99,
        "head_sha": _SHA,
        "origin": "main:push",
        "junit_file_count": 2,
    }

    # Newer merged PR run (2026-12-14) must beat older complete main run (2026-12-05)!
    routes[pulls_ep] = [
        {"number": 42, "merged_at": "2026-12-14T12:00:00Z", "head": {"sha": _SHA}}
    ]
    routes[
        f"{base}/workflows/ci.yml/runs?head_sha={_SHA}&event=pull_request&status=success&per_page=10"
    ] = {
        "workflow_runs": [
            {"id": 55, "head_sha": _SHA, "created_at": "2026-12-14T11:30:00Z"}
        ]
    }
    routes[f"{base}/runs/55/artifacts?per_page=100"] = {
        "artifacts": [_art(20, 0, 55), _art(21, 1, 55)]
    }
    zips.update({f"{base}/artifacts/20/zip": s0, f"{base}/artifacts/21/zip": s1})
    assert sdr.collect_junit_from_github(
        "o/r", tmp_path / "pr_wins", shard_count=2
    ) == {
        "run_id": 55,
        "head_sha": _SHA,
        "origin": "merged-pr#42",
        "junit_file_count": 2,
    }

    routes[f"{base}/runs/99/artifacts?per_page=100"] = {
        "artifacts": [_art(10, 0, 99), _art(11, 2, 99)]
    }
    assert sdr.collect_junit_from_github("o/r", tmp_path / "pr", shard_count=2) == {
        "run_id": 55,
        "head_sha": _SHA,
        "origin": "merged-pr#42",
        "junit_file_count": 2,
    }
    for repo_arg, run_id, pat in (
        ("o/r", 100, "lacks 2 shards"),
        ("o/r", 77, "not successful"),
        ("badrepo", None, "invalid GitHub repo"),
    ):
        with pytest.raises(sdr.ShardRefreshError, match=pat):
            sdr.collect_junit_from_github(
                repo_arg, tmp_path / f"x_{run_id}", shard_count=2, run_id=run_id
            )


def test_compute_drift_run_refresh_cli_and_read_only_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        sdr.compute_drift(
            {"a.py": 10.0}, {"a.py": 11.0}, drift_threshold=0.2, count_threshold=2
        )["drift_exceeded"]
        is False
    )
    bad = sdr.compute_drift(
        {"a.py": 10.0},
        {"a.py": 15.0, "b.py": 1.0},
        drift_threshold=0.2,
        count_threshold=1,
    )
    assert (bad["drift_exceeded"], bad["added_files"]) == (True, ["b.py"])
    assert sdr.compute_drift({}, {"a.py": 1.0})["total_relative_drift"] == 0.0

    repo = tmp_path / "repo"
    (repo / "pkg/tests").mkdir(parents=True)
    (repo / "pkg/tests/test_live.py").write_text("def test_a(): pass\n", "utf-8")
    manifest = repo / "shard_durations.json"
    orig = (
        json.dumps({"pkg/tests/test_live.py": 1.0, "pkg/tests/test_gone.py": 5.0})
        + "\n"
    )
    manifest.write_text(orig, "utf-8")
    junit, out = tmp_path / "junit-0.xml", tmp_path / "out"
    junit.write_text(_junit_xml([("pkg.tests.test_live", "test_a", 4.0)]), "utf-8")

    res = sdr.run_refresh(
        out,
        repo_root=repo,
        manifest_path=manifest,
        junit_globs=[str(junit)],
        thresholds=(0.20, 1),
    )
    assert (res["status"], manifest.read_text("utf-8")) == ("refreshed", orig)
    assert json.loads((out / "shard_durations.json").read_text("utf-8")) == {
        "pkg/tests/test_live.py": 4.0
    }
    assert (out / "drift-report.json").is_file()
    assert (out / "shard-durations.patch").is_file()
    assert "test_gone.py" in (out / "shard-durations.patch").read_text("utf-8")
    assert "ACTION RECOMMENDED" in (out / "drift-summary.md").read_text("utf-8")

    monkeypatch.setattr(sdr, "collect_junit_from_github", lambda *_a, **_k: None)
    assert (
        sdr.run_refresh(
            tmp_path / "nr",
            repo_root=repo,
            manifest_path=manifest,
            github=("o/r", 6, None),
        )["status"]
        == "no_source_run"
    )
    with pytest.raises(sdr.ShardRefreshError, match="invalid threshold"):
        sdr.run_refresh(out, junit_globs=[str(junit)], thresholds=(0.0, 1))
    with pytest.raises(sdr.ShardRefreshError, match="exactly one"):
        sdr.run_refresh(out)

    sf = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(sf))
    cli_s = (
        f"--repo-root {repo} --manifest {manifest} "
        f"--output-dir {tmp_path / 'co'} --junit-glob {junit} --github-summary"
    )
    assert sdr.main(cli_s.split()) == 0
    assert "Shard Durations Refresh" in sf.read_text("utf-8")

    raw = (_REPO / ".github/workflows/shard-durations-refresh.yml").read_text("utf-8")
    wf = yaml.safe_load(raw)
    assert wf["permissions"] == {"contents": "read"}
    assert set(wf["jobs"]["refresh-durations"]["permissions"].values()) == {"read"}
    assert "tooling.quality.shard_durations_refresh" in raw
    assert "pull-requests: write" not in raw
    assert "contents: write" not in raw


def test_checked_in_shard_durations_manifest_has_no_deleted_files() -> None:
    manifest = json.loads(
        (_REPO / "tooling/quality/shard_durations.json").read_text("utf-8")
    )
    dead = sorted(k for k in manifest if not (_REPO / k).is_file())
    assert dead == [], f"stale entries in shard_durations.json: {dead}"


def test_collect_junit_from_github_verifies_pr_tested_commit_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_head_sha = "a" * 40
    merge_sha = "b" * 40
    tampered_sha = "c" * 40
    base = "repos/o/r/actions"
    pulls_ep = (
        "repos/o/r/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=20"
    )
    s0_merge = _shard_zip(
        0, [("pkg.tests.test_a", "test_1", 1.0)], count=2, sha=merge_sha
    )
    s1_merge = _shard_zip(
        1, [("pkg.tests.test_b", "test_2", 2.0)], count=2, sha=merge_sha
    )
    s1_tampered = _shard_zip(
        1, [("pkg.tests.test_b", "test_2", 2.0)], count=2, sha=tampered_sha
    )
    tc_merge = _zip_bytes({"tested-commit": merge_sha.encode("utf-8")})
    tc_bad = _zip_bytes({"tested-commit": b"not-a-sha"})

    def _art(aid: int, name: str) -> dict[str, object]:
        return {"id": aid, "name": name, "expired": False}

    pr_runs_ep = (
        f"{base}/workflows/ci.yml/runs"
        f"?head_sha={pr_head_sha}&event=pull_request&status=success&per_page=10"
    )
    routes: dict[str, object] = {
        f"{base}/workflows/ci.yml/runs?branch=main&status=success&per_page=20": {
            "workflow_runs": []
        },
        pulls_ep: [
            {
                "number": 88,
                "merged_at": "2026-12-15T12:00:00Z",
                "head": {"sha": pr_head_sha},
            }
        ],
        pr_runs_ep: {
            "workflow_runs": [
                {
                    "id": 300,
                    "head_sha": pr_head_sha,
                    "event": "pull_request",
                    "created_at": "2026-12-15T11:30:00Z",
                }
            ]
        },
        f"{base}/runs/300": {
            "id": 300,
            "head_sha": pr_head_sha,
            "event": "pull_request",
            "conclusion": "success",
            "created_at": "2026-12-15T11:30:00Z",
        },
        f"{base}/runs/300/artifacts?per_page=100": {
            "artifacts": [
                _art(301, "backend-shard-0-300"),
                _art(302, "backend-shard-1-300"),
                _art(303, "tested-commit-300"),
            ]
        },
        f"{base}/runs/301": {
            "id": 301,
            "head_sha": pr_head_sha,
            "event": "push",
            "conclusion": "success",
            "created_at": "2026-12-15T11:45:00Z",
        },
        f"{base}/runs/301/artifacts?per_page=100": {
            "artifacts": [
                _art(311, "backend-shard-0-301"),
                _art(312, "backend-shard-1-301"),
                _art(313, "tested-commit-301"),
            ]
        },
    }
    zips: dict[str, bytes] = {
        f"{base}/artifacts/301/zip": s0_merge,
        f"{base}/artifacts/302/zip": s1_merge,
        f"{base}/artifacts/303/zip": tc_merge,
        f"{base}/artifacts/311/zip": s0_merge,
        f"{base}/artifacts/312/zip": s1_merge,
        f"{base}/artifacts/313/zip": tc_merge,
    }
    monkeypatch.setattr(
        sdr,
        "_gh",
        lambda ep, **_kw: zips[ep] if ep in zips else json.dumps(routes[ep]).encode(),
    )

    # Real PR run: pr.head.sha = a*40, tested-commit = b*40, shards = b*40.
    assert sdr.collect_junit_from_github("o/r", tmp_path / "pr_ok", shard_count=2) == {
        "run_id": 300,
        "head_sha": pr_head_sha,
        "origin": "merged-pr#88",
        "junit_file_count": 2,
    }
    assert sdr.collect_junit_from_github(
        "o/r", tmp_path / "explicit_pr", shard_count=2, run_id=300
    ) == {
        "run_id": 300,
        "head_sha": pr_head_sha,
        "origin": "explicit:300",
        "junit_file_count": 2,
    }

    # Tampered shard commit c*40 must fail closed even when tested-commit is b*40.
    zips[f"{base}/artifacts/302/zip"] = s1_tampered
    with pytest.raises(sdr.ShardRefreshError, match="provenance mismatch"):
        sdr.collect_junit_from_github("o/r", tmp_path / "pr_tampered", shard_count=2)

    # Malformed tested-commit artifact must fail closed.
    zips[f"{base}/artifacts/302/zip"] = s1_merge
    zips[f"{base}/artifacts/303/zip"] = tc_bad
    with pytest.raises(sdr.ShardRefreshError, match="tested-commit"):
        sdr.collect_junit_from_github("o/r", tmp_path / "pr_bad_tc", shard_count=2)

    # Non-PR push run whose tested-commit disagrees with head_sha must fail closed.
    with pytest.raises(sdr.ShardRefreshError, match="provenance mismatch"):
        sdr.collect_junit_from_github(
            "o/r", tmp_path / "push_mismatch", shard_count=2, run_id=301
        )

    # Attempt-suffixed artifacts (-a1 / -a2) pick highest attempt per shard,
    # ignore lower debug attempts (backend-shard-debug-0-300-a1), and paginate >100.
    s0_a2 = _shard_zip(
        0, [("pkg.tests.test_a", "test_1", 3.25)], count=2, sha=merge_sha
    )
    filler = [_art(500 + i, f"unrelated-{i}-300") for i in range(98)]
    routes[f"{base}/runs/300/artifacts?per_page=100&page=1"] = {
        "total_count": 103,
        "artifacts": [
            _art(401, "backend-shard-0-300-a1"),
            _art(404, "backend-shard-debug-0-300-a1"),
            *filler,
        ],
    }
    routes[f"{base}/runs/300/artifacts?per_page=100&page=2"] = {
        "total_count": 103,
        "artifacts": [
            _art(402, "backend-shard-0-300-a2"),
            _art(403, "backend-shard-1-300-a1"),
            _art(405, "tested-commit-300"),
        ],
    }
    # Keep page=1 fallback alias if queried without &page=1
    routes[f"{base}/runs/300/artifacts?per_page=100"] = routes[
        f"{base}/runs/300/artifacts?per_page=100&page=1"
    ]
    zips.update(
        {
            f"{base}/artifacts/401/zip": s1_tampered,
            f"{base}/artifacts/402/zip": s0_a2,
            f"{base}/artifacts/403/zip": s1_merge,
            f"{base}/artifacts/405/zip": tc_merge,
        }
    )
    assert sdr.collect_junit_from_github(
        "o/r", tmp_path / "attempt_a2_ok", shard_count=2, run_id=300
    ) == {
        "run_id": 300,
        "head_sha": pr_head_sha,
        "origin": "explicit:300",
        "junit_file_count": 2,
    }

    # If highest attempt for shard 0 is a failed debug artifact (a3), run is rejected!
    routes[f"{base}/runs/300/artifacts?per_page=100&page=2"] = {
        "total_count": 104,
        "artifacts": [
            _art(402, "backend-shard-0-300-a2"),
            _art(406, "backend-shard-debug-0-300-a3"),
            _art(403, "backend-shard-1-300-a1"),
            _art(405, "tested-commit-300"),
        ],
    }
    with pytest.raises(sdr.ShardRefreshError, match="failed highest-attempt shard"):
        sdr.collect_junit_from_github(
            "o/r", tmp_path / "attempt_a3_failed", shard_count=2, run_id=300
        )
