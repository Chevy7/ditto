"""Weekly shard_durations.json drift detection and refresh artifact generator."""

from __future__ import annotations

import argparse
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
from collections.abc import Mapping, Sequence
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
_SHARD_ART_RE = re.compile(r"^backend-shard-(\d+)-(\d+)$")
_MAIN_EVENTS = frozenset({"push", "workflow_dispatch", "schedule"})
_MAX_MEMBER, _MAX_ARCHIVE = 32 * 1024 * 1024, 64 * 1024 * 1024


class ShardRefreshError(RuntimeError):
    """Raised when GitHub evidence retrieval or manifest refresh fails."""


def _gh(endpoint: str) -> bytes:
    if (gh := shutil.which("gh")) is None:
        raise ShardRefreshError("gh CLI required for --from-github")
    p = subprocess.run([gh, "api", endpoint], capture_output=True, check=False)  # noqa: S603
    if p.returncode != 0:
        raise ShardRefreshError(p.stderr.decode(errors="replace").strip() or endpoint)
    return p.stdout


def _gh_json(endpoint: str) -> object:
    try:
        return json.loads(_gh(endpoint).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ShardRefreshError(f"invalid JSON from {endpoint}") from exc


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
                pp = PurePosixPath(info.filename)
                total += info.file_size
                if (
                    pp.is_absolute()
                    or ".." in pp.parts
                    or info.file_size > _MAX_MEMBER
                    or total > _MAX_ARCHIVE
                ):
                    raise ShardRefreshError(f"unsafe zip member: {info.filename!r}")
                if pp.name == f"shard-{shard_index}.json":
                    mraw = zf.read(info)
                elif _JUNIT_RE.fullmatch(pp.name):
                    out = dest / f"s{shard_index}-{pp.name}"
                    out.write_bytes(zf.read(info))
                    extracted.append(out)
        if mraw is None:
            raise ShardRefreshError(f"shard-{shard_index}.json missing")
        rep = json.loads(mraw.decode("utf-8"))
    except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ShardRefreshError(f"bad shard archive/manifest: {exc}") from exc
    exp = ("passed", shard_index, shard_count, expected_sha)
    if (
        not isinstance(rep, dict)
        or tuple(rep.get(k) for k in ("status", "index", "count", "commit")) != exp
    ):
        raise ShardRefreshError(f"shard-{shard_index}.json provenance mismatch")
    return sorted(extracted)


def _try_run(
    repo: str,
    dest: Path,
    rid: int,
    sha: str,
    origin: str,
    shard_count: int,
    *,
    strict: bool = False,
) -> dict[str, object] | None:
    arts = _gh_json(f"repos/{repo}/actions/runs/{rid}/artifacts?per_page=100")
    by_idx: dict[int, int] = {}
    for a in (arts.get("artifacts") if isinstance(arts, dict) else ()) or ():
        if (
            isinstance(a, dict)
            and not a.get("expired")
            and (m := _SHARD_ART_RE.fullmatch(str(a.get("name", ""))))
            and int(m.group(2)) == rid
        ):
            i = int(m.group(1))
            if i >= shard_count:
                if strict:
                    raise ShardRefreshError(f"run {rid} has shard {i} >= {shard_count}")
                return None
            by_idx[i] = max(by_idx.get(i, -1), int(a["id"]))
    if set(by_idx) != set(range(shard_count)):
        if strict:
            raise ShardRefreshError(f"run {rid} lacks {shard_count} shards")
        return None
    files = []
    for idx, aid in sorted(by_idx.items()):
        z = _gh(f"repos/{repo}/actions/artifacts/{aid}/zip")
        kw = {"shard_index": idx, "shard_count": shard_count, "expected_sha": sha}
        files.extend(extract_junit_files(z, dest, **kw))
    return {
        "run_id": rid,
        "head_sha": sha,
        "origin": origin,
        "junit_file_count": len(files),
    }


def _merged_pr_cands(repo: str) -> list[tuple[int, str, str]]:
    q = "state=closed&base=main&sort=updated&direction=desc&per_page=20"
    pulls = _gh_json(f"repos/{repo}/pulls?{q}")
    out: list[tuple[int, str, str]] = []
    for pr in pulls if isinstance(pulls, list) else ():
        head = pr.get("head") if isinstance(pr, dict) else None
        sha = head.get("sha") if isinstance(head, dict) else None
        if not (
            isinstance(pr, dict)
            and pr.get("merged_at")
            and pr.get("number")
            and isinstance(sha, str)
            and sha
        ):
            continue
        data = _gh_json(
            f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={sha}&event=pull_request&status=success&per_page=10"
        )
        for r in (data.get("workflow_runs") if isinstance(data, dict) else ()) or ():
            if isinstance(r, dict) and isinstance(r.get("id"), int):
                out.append((int(r["id"]), sha, f"merged-pr#{pr['number']}"))
    return out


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
        return _try_run(
            repo,
            dest,
            run_id,
            str(run["head_sha"]),
            f"explicit:{run_id}",
            shard_count,
            strict=True,
        )
    data = _gh_json(
        f"repos/{repo}/actions/workflows/ci.yml/runs?branch=main&status=success&per_page=20"
    )
    runs = (data.get("workflow_runs") if isinstance(data, dict) else ()) or ()
    cands = [
        (int(r["id"]), str(r["head_sha"]), f"main:{r.get('event')}")
        for r in runs
        if isinstance(r, dict)
        and r.get("event") in _MAIN_EVENTS
        and r.get("head_branch") == "main"
    ]
    for rid, sha, origin in cands:
        if found := _try_run(repo, dest, rid, sha, origin, shard_count):
            return found
    for rid, sha, origin in _merged_pr_cands(repo):
        if found := _try_run(repo, dest, rid, sha, origin, shard_count):
            return found
    return None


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


def _emit(out: Path, data: dict[str, object], md: str, dur: str | None = None) -> None:
    if dur is not None:
        (out / "shard_durations.json").write_text(dur, "utf-8")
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
    """Run read-only shard duration refresh and emit JSON + Markdown artifacts."""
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
        if manifest_path.is_file():
            shutil.copy2(manifest_path, cand)
        try:
            new_d = refresh_durations(globs, cand, root=repo_root, prune=True)
        except ShardError as exc:
            raise ShardRefreshError(str(exc)) from exc
        new_text = cand.read_text("utf-8")
    rep = compute_drift(old_d, new_d, drift_threshold=d_th, count_threshold=c_th)
    verdict = "ACTION RECOMMENDED" if rep["drift_exceeded"] else "OK"
    md = (
        f"## Shard Durations Refresh\n\n- Status: **{verdict}**\n"
        f"- Files: {rep['old_file_count']} -> {rep['new_file_count']}\n"
        f"- Total: {rep['total_seconds_old']}s -> {rep['total_seconds_new']}s\n"
    )
    payload: dict[str, object] = {"status": "refreshed", "source": src, "report": rep}
    _emit(output_dir, payload, md, new_text)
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
