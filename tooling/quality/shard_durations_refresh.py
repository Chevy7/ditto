"""Weekly shard_durations.json drift detection and refresh artifact generator."""

from __future__ import annotations

import argparse
import difflib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from tooling.quality.test_selection import DEFAULT_SHARD_COUNT
from tooling.quality.test_shards import (
    ShardError,
    read_duration_manifest,
    refresh_durations,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_MANIFEST = Path(__file__).with_name("shard_durations.json")
_JUNIT_RE = re.compile(r"^junit-[A-Za-z0-9_.-]+\.xml$")
_SHARD_ART_RE = re.compile(r"^backend-shard-(debug-)?(\d+)-(\d+)(?:-a(\d+))?$")
_MAX_ARTIFACT_PAGES = 10
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ZERO_SHA = "0" * 40
_MAIN_EVENTS = frozenset({"push", "workflow_dispatch", "schedule"})
_ZIP_CHUNK_BYTES = 64 * 1024
_MAX_MEMBER, _MAX_ARCHIVE = 32 * 1024 * 1024, 64 * 1024 * 1024
_GH_JSON_TIMEOUT = 60
_GH_ARTIFACT_TIMEOUT = 120


class ShardRefreshError(RuntimeError):
    """Raised when GitHub evidence retrieval or manifest refresh fails."""


@dataclass(frozen=True)
class _RunCandidate:
    run_id: int
    head_sha: str
    origin: str
    created_at: str
    artifacts: Mapping[int, int]
    event: str = ""
    tested_commit_artifact_id: int | None = None


def _iso_timestamp(raw: str) -> float:
    if not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _freshness_key(created_at: str, run_id: int) -> tuple[float, int]:
    return (_iso_timestamp(created_at), run_id)


def _gh(endpoint: str, *, timeout: int = _GH_JSON_TIMEOUT) -> bytes:
    if (gh := shutil.which("gh")) is None:
        raise ShardRefreshError("gh CLI required for --from-github")
    try:
        p = subprocess.run(  # noqa: S603 - fixed gh executable
            [gh, "api", endpoint],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ShardRefreshError(
            f"gh api timed out after {timeout}s: {endpoint}"
        ) from exc
    except OSError as exc:
        raise ShardRefreshError(f"gh api failed to start: {exc}") from exc
    if p.returncode != 0:
        raise ShardRefreshError(p.stderr.decode(errors="replace").strip() or endpoint)
    return p.stdout


def _gh_json(endpoint: str) -> object:
    try:
        return json.loads(_gh(endpoint, timeout=_GH_JSON_TIMEOUT).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ShardRefreshError(f"invalid JSON from {endpoint}") from exc


def _check_zip_size(name: str, size: int, remaining_archive_bytes: int) -> None:
    if size > _MAX_MEMBER:
        raise ShardRefreshError(f"unsafe zip member exceeds size cap: {name!r}")
    if size > remaining_archive_bytes:
        raise ShardRefreshError(f"unsafe zip archive exceeds size cap: {name!r}")


def _read_zip_member_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    remaining_archive_bytes: int,
) -> bytes:
    """Stream-read a zip member while enforcing caps on actual decompressed bytes."""
    _check_zip_size(info.filename, info.file_size, remaining_archive_bytes)
    chunks: list[bytes] = []
    member_bytes = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(_ZIP_CHUNK_BYTES)
            if not chunk:
                break
            member_bytes += len(chunk)
            _check_zip_size(info.filename, member_bytes, remaining_archive_bytes)
            chunks.append(chunk)
    return b"".join(chunks)


def _extract_tested_commit(zip_bytes: bytes, *, run_id: int) -> str:
    """Extract and validate the 40-hex commit SHA from ``tested-commit-{run_id}``."""
    raw: bytes | None = None
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                pp = PurePosixPath(info.filename)
                if pp.is_absolute() or ".." in pp.parts:
                    raise ShardRefreshError(f"unsafe zip member: {info.filename!r}")
                if pp.name != "tested-commit":
                    continue
                raw = _read_zip_member_bounded(
                    zf, info, remaining_archive_bytes=_MAX_ARCHIVE - total
                )
                total += len(raw)
                break
        if raw is None:
            raise ShardRefreshError(f"tested-commit-{run_id} member missing")
        sha = raw.decode("utf-8").strip()
    except (zipfile.BadZipFile, zlib.error, EOFError, UnicodeDecodeError) as exc:
        raise ShardRefreshError(f"bad tested-commit-{run_id} archive: {exc}") from exc
    if not _SHA_RE.fullmatch(sha) or sha == _ZERO_SHA:
        raise ShardRefreshError(f"tested-commit-{run_id} has invalid SHA: {sha!r}")
    return sha


def _classify_zip_member(
    info: zipfile.ZipInfo, *, shard_index: int, total: int
) -> tuple[str | None, PurePosixPath]:
    pp = PurePosixPath(info.filename)
    if pp.is_absolute() or ".." in pp.parts:
        raise ShardRefreshError(f"unsafe zip member: {info.filename!r}")
    if pp.name == f"shard-{shard_index}.json":
        return "manifest", pp
    if _JUNIT_RE.fullmatch(pp.name):
        return "junit", pp
    if info.file_size > _MAX_MEMBER or total + info.file_size > _MAX_ARCHIVE:
        raise ShardRefreshError(
            f"unsafe zip member exceeds size cap: {info.filename!r}"
        )
    return None, pp


def extract_junit_files(
    zip_bytes: bytes,
    dest: Path,
    *,
    shard_index: int,
    shard_count: int,
    expected_sha: str,
) -> list[Path]:
    """Extract verified junit-*.xml members safely, checking shard provenance."""
    dest.mkdir(parents=True, exist_ok=True)
    extracted, mraw, total = [], None, 0
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                kind, pp = _classify_zip_member(
                    info, shard_index=shard_index, total=total
                )
                if kind is None:
                    continue
                data = _read_zip_member_bounded(
                    zf, info, remaining_archive_bytes=_MAX_ARCHIVE - total
                )
                total += len(data)
                if kind == "manifest":
                    mraw = data
                else:
                    out = dest / f"s{shard_index}-{pp.name}"
                    out.write_bytes(data)
                    extracted.append(out)
        if mraw is None:
            raise ShardRefreshError(f"shard-{shard_index}.json missing")
        rep = json.loads(mraw.decode("utf-8"))
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as exc:
        raise ShardRefreshError(f"bad shard archive/manifest: {exc}") from exc
    exp = ("passed", shard_index, shard_count, expected_sha)
    if (
        not isinstance(rep, dict)
        or tuple(rep.get(k) for k in ("status", "index", "count", "commit")) != exp
    ):
        raise ShardRefreshError(f"shard-{shard_index}.json provenance mismatch")
    return sorted(extracted)


def _parse_shard_artifact_entry(
    a: object, rid: int
) -> tuple[str, int, int, int, int] | None:
    if not isinstance(a, dict) or a.get("expired"):
        return None
    name, aid = str(a.get("name", "")), a.get("id")
    if not isinstance(aid, int) or isinstance(aid, bool):
        return None
    if name == f"tested-commit-{rid}":
        return ("tested-commit", -1, 1, 0, aid)
    m = _SHARD_ART_RE.fullmatch(name)
    if m is None or int(m.group(3)) != rid:
        return None
    is_debug = 1 if m.group(1) else 0
    attempt = int(m.group(4)) if m.group(4) is not None else 1
    return ("shard", int(m.group(2)), attempt, is_debug, aid) if attempt >= 1 else None


_ARTIFACTS_PER_PAGE = 100


def _artifacts_from_page(doc: object) -> list[object]:
    if not isinstance(doc, dict):
        return []
    raw = doc.get("artifacts")
    return list(raw) if isinstance(raw, list) else []


def _list_run_artifacts(repo: str, rid: int) -> list[object]:
    ep = f"repos/{repo}/actions/runs/{rid}/artifacts?per_page={_ARTIFACTS_PER_PAGE}"
    first = _gh_json(ep)
    batch = _artifacts_from_page(first)
    total = first.get("total_count") if isinstance(first, dict) else None
    if (
        not isinstance(total, int)
        or isinstance(total, bool)
        or total <= _ARTIFACTS_PER_PAGE
    ):
        return batch
    for page in range(2, _MAX_ARTIFACT_PAGES + 1):
        items = _artifacts_from_page(_gh_json(f"{ep}&page={page}"))
        if not items:
            break
        batch.extend(items)
        if len(batch) >= total:
            break
    return batch


def _reject_shard_run(strict: bool, message: str) -> None:
    if strict:
        raise ShardRefreshError(message)


def _complete_shard_artifacts(
    repo: str,
    rid: int,
    shard_count: int,
    *,
    strict: bool = False,
) -> tuple[dict[int, int], int | None] | None:
    ranked_by_idx: dict[int, tuple[int, int, int]] = {}
    tested_commit_aid: int | None = None
    for a in _list_run_artifacts(repo, rid):
        parsed = _parse_shard_artifact_entry(a, rid)
        if parsed is None:
            continue
        kind, idx, attempt, is_debug, aid = parsed
        if kind == "tested-commit":
            tested_commit_aid = max(tested_commit_aid or -1, aid)
            continue
        if idx >= shard_count:
            _reject_shard_run(strict, f"run {rid} has shard {idx} >= {shard_count}")
            return None
        # For the same attempt, a debug failure marker outranks a gate entry so mixed
        # or failed highest attempts never silently borrow an older passing attempt.
        if (attempt, is_debug, aid) > ranked_by_idx.get(idx, (-1, -1, -1)):
            ranked_by_idx[idx] = (attempt, is_debug, aid)
    if any(triple[1] == 1 for triple in ranked_by_idx.values()):
        _reject_shard_run(strict, f"run {rid} has failed highest-attempt shard")
        return None
    by_idx = {i: triple[2] for i, triple in ranked_by_idx.items()}
    if set(by_idx) != set(range(shard_count)):
        _reject_shard_run(strict, f"run {rid} lacks {shard_count} shards")
        return None
    return by_idx, tested_commit_aid


def _resolve_expected_sha(repo: str, cand: _RunCandidate) -> str:
    """Resolve authoritative commit SHA stamped into shard manifests for ``cand``."""
    if cand.tested_commit_artifact_id is None:
        return cand.head_sha
    tc_zip = _gh(
        f"repos/{repo}/actions/artifacts/{cand.tested_commit_artifact_id}/zip",
        timeout=_GH_ARTIFACT_TIMEOUT,
    )
    tested_sha = _extract_tested_commit(tc_zip, run_id=cand.run_id)
    if cand.event != "pull_request" and tested_sha != cand.head_sha:
        raise ShardRefreshError(f"tested-commit-{cand.run_id} provenance mismatch")
    return tested_sha


def _download_candidate(
    repo: str, dest: Path, cand: _RunCandidate, shard_count: int
) -> dict[str, object]:
    expected_sha = _resolve_expected_sha(repo, cand)
    files = []
    for idx, aid in sorted(cand.artifacts.items()):
        z = _gh(
            f"repos/{repo}/actions/artifacts/{aid}/zip", timeout=_GH_ARTIFACT_TIMEOUT
        )
        kw = {
            "shard_index": idx,
            "shard_count": shard_count,
            "expected_sha": expected_sha,
        }
        files.extend(extract_junit_files(z, dest, **kw))
    return {
        "run_id": cand.run_id,
        "head_sha": cand.head_sha,
        "origin": cand.origin,
        "junit_file_count": len(files),
    }


def _find_freshest_main_candidate(repo: str, shard_count: int) -> _RunCandidate | None:
    data = _gh_json(
        f"repos/{repo}/actions/workflows/ci.yml/runs?branch=main&status=success&per_page=20"
    )
    runs = (data.get("workflow_runs") if isinstance(data, dict) else ()) or ()
    qualifying = [
        r
        for r in runs
        if isinstance(r, dict)
        and isinstance(r.get("id"), int)
        and not isinstance(r.get("id"), bool)
        and r.get("event") in _MAIN_EVENTS
        and r.get("head_branch") == "main"
        and isinstance(r.get("head_sha"), str)
        and bool(r.get("head_sha"))
    ]
    qualifying.sort(
        key=lambda r: _freshness_key(str(r.get("created_at") or ""), int(r["id"])),
        reverse=True,
    )
    for r in qualifying:
        rid = int(r["id"])
        found = _complete_shard_artifacts(repo, rid, shard_count)
        if found is not None:
            arts, tc_aid = found
            return _RunCandidate(
                run_id=rid,
                head_sha=str(r["head_sha"]),
                origin=f"main:{r.get('event')}",
                created_at=str(r.get("created_at") or ""),
                artifacts=arts,
                event=str(r.get("event") or ""),
                tested_commit_artifact_id=tc_aid,
            )
    return None


def _find_freshest_merged_pr_candidate(
    repo: str, shard_count: int
) -> _RunCandidate | None:
    q = "state=closed&base=main&sort=updated&direction=desc&per_page=20"
    pulls = _gh_json(f"repos/{repo}/pulls?{q}")
    merged_prs = [
        pr
        for pr in (pulls if isinstance(pulls, list) else ())
        if isinstance(pr, dict)
        and isinstance(pr.get("merged_at"), str)
        and bool(pr.get("merged_at"))
        and isinstance(pr.get("number"), int)
        and not isinstance(pr.get("number"), bool)
        and isinstance(pr.get("head"), dict)
        and isinstance(pr["head"].get("sha"), str)
        and bool(pr["head"].get("sha"))
    ]
    merged_prs.sort(
        key=lambda pr: (_iso_timestamp(str(pr["merged_at"])), int(pr["number"])),
        reverse=True,
    )
    for pr in merged_prs:
        sha = str(pr["head"]["sha"])
        data = _gh_json(
            f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={sha}&event=pull_request&status=success&per_page=10"
        )
        runs = [
            r
            for r in (
                (data.get("workflow_runs") if isinstance(data, dict) else ()) or ()
            )
            if isinstance(r, dict)
            and isinstance(r.get("id"), int)
            and not isinstance(r.get("id"), bool)
        ]
        runs.sort(
            key=lambda r: _freshness_key(str(r.get("created_at") or ""), int(r["id"])),
            reverse=True,
        )
        for r in runs:
            rid = int(r["id"])
            found = _complete_shard_artifacts(repo, rid, shard_count)
            if found is not None:
                arts, tc_aid = found
                return _RunCandidate(
                    run_id=rid,
                    head_sha=sha,
                    origin=f"merged-pr#{pr['number']}",
                    created_at=str(r.get("created_at") or ""),
                    artifacts=arts,
                    event="pull_request",
                    tested_commit_artifact_id=tc_aid,
                )
    return None


def collect_junit_from_github(
    repo: str,
    dest: Path,
    *,
    shard_count: int = DEFAULT_SHARD_COUNT,
    run_id: int | None = None,
) -> dict[str, object] | None:
    """Download complete shard JUnit XMLs from explicit, main, or merged-PR CI run."""
    if not repo or "/" not in repo:
        raise ShardRefreshError(f"invalid GitHub repo: {repo!r}")
    if run_id is not None:
        run = _gh_json(f"repos/{repo}/actions/runs/{run_id}")
        if not isinstance(run, dict) or run.get("conclusion") != "success":
            raise ShardRefreshError(f"run {run_id} is not successful")
        found = _complete_shard_artifacts(repo, run_id, shard_count, strict=True)
        if found is None:
            raise ShardRefreshError(f"run {run_id} missing shard artifacts")
        arts, tc_aid = found
        head_sha = run.get("head_sha")
        if not isinstance(head_sha, str) or not head_sha:
            raise ShardRefreshError(f"run {run_id} missing head_sha")
        cand = _RunCandidate(
            run_id=run_id,
            head_sha=head_sha,
            origin=f"explicit:{run_id}",
            created_at=str(run.get("created_at") or ""),
            artifacts=arts,
            event=str(run.get("event") or ""),
            tested_commit_artifact_id=tc_aid,
        )
        return _download_candidate(repo, dest, cand, shard_count)

    candidates = [
        cand
        for cand in (
            _find_freshest_main_candidate(repo, shard_count),
            _find_freshest_merged_pr_candidate(repo, shard_count),
        )
        if cand is not None
    ]
    if not candidates:
        return None
    winner = max(candidates, key=lambda c: _freshness_key(c.created_at, c.run_id))
    return _download_candidate(repo, dest, winner, shard_count)


def compute_drift(
    old: Mapping[str, float],
    new: Mapping[str, float],
    *,
    drift_threshold: float = 0.20,
    count_threshold: int = 10,
) -> dict[str, object]:
    """Compute duration and membership drift between two shard manifests."""
    added, removed = sorted(set(new) - set(old)), sorted(set(old) - set(new))
    t_old, t_new = round(sum(old.values()), 3), round(sum(new.values()), 3)
    t_rel = 0.0 if t_old == 0.0 else abs(t_new - t_old) / t_old
    delta = len(added) + len(removed)
    reasons = [
        m
        for ok, m in (
            (t_rel >= drift_threshold, f"total drift {t_rel:.1%}"),
            (delta >= count_threshold, f"file delta {delta}"),
        )
        if ok
    ]
    res_d: dict[str, object] = {
        "old_file_count": len(old),
        "new_file_count": len(new),
        "added_files": added,
        "removed_files": removed,
        "total_seconds_old": t_old,
        "total_seconds_new": t_new,
        "total_relative_drift": round(t_rel, 4),
        "drift_exceeded": bool(reasons),
        "drift_reasons": reasons,
    }
    return res_d


def _emit(
    out: Path,
    data: dict[str, object],
    md: str,
    dur: str | None = None,
    patch_text: str | None = None,
) -> None:
    if dur is not None:
        (out / "shard_durations.json").write_text(dur, "utf-8")
    if patch_text is not None:
        (out / "shard-durations.patch").write_text(patch_text, "utf-8")
    (out / "drift-report.json").write_text(json.dumps(data, indent=2) + "\n", "utf-8")
    (out / "drift-summary.md").write_text(md, "utf-8")


def run_refresh(
    output_dir: Path = Path("build/shard-durations-refresh"),
    *,
    repo_root: Path = _REPO_ROOT,
    manifest_path: Path = _DEFAULT_MANIFEST,
    junit_globs: Sequence[str] = (),
    github: tuple[str, int, int | None] | None = None,
    thresholds: tuple[float, int] = (0.20, 10),
) -> dict[str, object]:
    """Run read-only shard refresh and emit JSON, patch, and Markdown artifacts."""
    d_th, c_th = thresholds
    if (
        not (math.isfinite(d_th) and d_th > 0.0)
        or c_th < 0
        or (github and github[1] < 1)
    ):
        raise ShardRefreshError("invalid threshold or shard_count")
    if bool(junit_globs) == bool(github):
        raise ShardRefreshError("specify exactly one of --from-github or --junit-glob")
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="shard-refresh-") as td:
        src, globs = None, tuple(junit_globs)
        if github is not None:
            jdir = Path(td) / "junits"
            src = collect_junit_from_github(
                github[0], jdir, shard_count=github[1], run_id=github[2]
            )
            if src is None:
                res: dict[str, object] = {
                    "status": "no_source_run",
                    "source": None,
                    "report": None,
                }
                _emit(output_dir, res, "## Shard Durations Refresh\n\nNo run.\n")
                return res
            globs = (str(jdir / "*.xml"),)
        old_d, cand = read_duration_manifest(manifest_path), Path(td) / "d.json"
        old_text = manifest_path.read_text("utf-8") if manifest_path.is_file() else ""
        if manifest_path.is_file():
            shutil.copy2(manifest_path, cand)
        try:
            new_d = refresh_durations(globs, cand, root=repo_root, prune=True)
        except ShardError as exc:
            raise ShardRefreshError(str(exc)) from exc
        new_text = cand.read_text("utf-8")
    patch_text = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile="a/tooling/quality/shard_durations.json",
            tofile="b/tooling/quality/shard_durations.json",
        )
    )
    rep = compute_drift(old_d, new_d, drift_threshold=d_th, count_threshold=c_th)
    verdict = "ACTION RECOMMENDED" if rep["drift_exceeded"] else "OK"
    md = (
        f"## Shard Durations Refresh\n\n- Status: **{verdict}**\n"
        f"- Files: {rep['old_file_count']} -> {rep['new_file_count']}\n"
        f"- Total: {rep['total_seconds_old']}s -> {rep['total_seconds_new']}s\n"
    )
    payload: dict[str, object] = {"status": "refreshed", "source": src, "report": rep}
    _emit(output_dir, payload, md, new_text, patch_text)
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for weekly or local shard duration refresh."""
    p = argparse.ArgumentParser(description=__doc__)
    defs = (
        ("--repo-root", _REPO_ROOT),
        ("--manifest", _DEFAULT_MANIFEST),
        ("--output-dir", Path("build/shard-durations-refresh")),
    )
    for f, d in defs:
        p.add_argument(f, type=Path, default=d)
    p.add_argument("--junit-glob", action="append", default=[])
    p.add_argument("--from-github", action="store_true")
    p.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    p.add_argument("--shard-count", type=int, default=DEFAULT_SHARD_COUNT)
    p.add_argument("--run-id", type=int, default=None)
    p.add_argument("--drift-threshold", type=float, default=0.20)
    p.add_argument("--count-threshold", type=int, default=10)
    p.add_argument("--github-summary", action="store_true")
    a = p.parse_args(argv)
    gh_arg = (a.repo, a.shard_count, a.run_id) if a.from_github else None
    run_refresh(
        a.output_dir,
        repo_root=a.repo_root,
        manifest_path=a.manifest,
        junit_globs=a.junit_glob,
        github=gh_arg,
        thresholds=(a.drift_threshold, a.count_threshold),
    )
    text = (a.output_dir / "drift-summary.md").read_text("utf-8")
    if a.github_summary and (ss := os.environ.get("GITHUB_STEP_SUMMARY")):
        with Path(ss).open("a", encoding="utf-8") as fh:
            fh.write(text)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
