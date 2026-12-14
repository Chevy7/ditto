"""Machine-verify PR merge evidence behind narrowed main-push CI (pure stdlib)."""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import NamedTuple

VERIFIED, FULL_REQUIRED = "verified", "full-required"
_SHA_LEN, _HEX = 40, frozenset("0123456789abcdef")
_ZERO_SHA, _FAST_P, _DEEP_P = "0" * 40, "tested-commit-", "tested-commit-deep-"


class _Spec(NamedTuple):
    workflow: str
    gate: str
    prefix: str


_FAST_SPEC = _Spec("ci.yml", "CI gate", _FAST_P)
_DEEP_SPEC = _Spec("deep-ci.yml", "Deep CI gate", _DEEP_P)


class EvidenceApiError(RuntimeError):
    """GitHub API evidence lookup failed."""


def _is_sha(v: object) -> bool:
    return (
        isinstance(v, str) and len(v) == _SHA_LEN and v != _ZERO_SHA and set(v) <= _HEX
    )


def _repo() -> str:
    return os.environ.get("GITHUB_REPOSITORY", "Chevy7/ditto")


def _gh_raw(endpoint: str, *, timeout: int = 60) -> bytes:
    gh = shutil.which("gh") or "gh"
    try:
        proc = subprocess.run(  # noqa: S603 - fixed gh api call
            [gh, "api", endpoint], capture_output=True, timeout=timeout, check=False
        )
    except (subprocess.TimeoutExpired, OSError) as err:
        raise EvidenceApiError(f"gh api failed: {err}") from err
    if proc.returncode != 0:
        msg = proc.stderr.decode(errors="replace").strip()[:300]
        raise EvidenceApiError(f"gh api {endpoint[:80]} failed: {msg}")
    return proc.stdout


def _gh(endpoint: str) -> object:
    try:
        return json.loads(_gh_raw(endpoint).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise EvidenceApiError(f"malformed JSON: {err}") from err


def _tested_commit(run_id: int, prefix: str) -> str | None:
    data = _gh(f"repos/{_repo()}/actions/runs/{run_id}/artifacts?per_page=100")
    for art in data.get("artifacts", ()) if isinstance(data, dict) else ():
        if not isinstance(art, dict) or art.get("expired") is True:
            continue
        name, aid = str(art.get("name", "")), art.get("id")
        if (
            not name.startswith(prefix)
            or (prefix == _FAST_P and name.startswith(_DEEP_P))
            or not isinstance(aid, int)
        ):
            continue
        blob = _gh_raw(f"repos/{_repo()}/actions/artifacts/{aid}/zip", timeout=120)
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            for m in zf.namelist():
                if Path(m).name == "tested-commit" and (
                    c := zf.read(m).decode("utf-8").strip()
                ):
                    return c
    return None


def _merged_pr_for(commit_sha: str) -> dict[str, object]:
    pulls = _gh(f"repos/{_repo()}/commits/{commit_sha}/pulls")
    for cand in pulls if isinstance(pulls, list) else ():
        if isinstance(cand, dict):
            det = _gh(f"repos/{_repo()}/pulls/{cand.get('number')}")
            if (
                isinstance(det, dict)
                and det.get("merged") is True
                and det.get("merge_commit_sha") == commit_sha
            ):
                return det
    return {}


def _tree_oid(sha: str) -> str:
    c = _gh(f"repos/{_repo()}/git/commits/{sha}")
    tree = c.get("tree") if isinstance(c, dict) else None
    oid = tree.get("sha") if isinstance(tree, dict) else None
    if not isinstance(oid, str):
        raise EvidenceApiError(f"commit {sha} has no tree oid")
    return oid


def _latest_gate(head_sha: str, spec: _Spec) -> tuple[int | None, str | None]:
    q = f"head_sha={head_sha}&event=pull_request&per_page=100"
    runs = _gh(f"repos/{_repo()}/actions/workflows/{spec.workflow}/runs?{q}")
    items = runs.get("workflow_runs", ()) if isinstance(runs, dict) else ()
    cands = [
        r
        for r in items
        if isinstance(r, dict)
        and r.get("event") == "pull_request"
        and isinstance(r.get("id"), int)
    ]
    if not cands:
        return None, None
    latest = max(cands, key=lambda r: int(str(r["id"])))
    rid = latest.get("id")
    if latest.get("conclusion") != "success" or not isinstance(rid, int):
        return None, None
    jd = _gh(f"repos/{_repo()}/actions/runs/{rid}/jobs?per_page=100")
    jobs = jd.get("jobs", ()) if isinstance(jd, dict) else ()
    ok = any(
        isinstance(j, dict)
        and j.get("name") == spec.gate
        and j.get("conclusion") == "success"
        for j in jobs
    )
    return (rid, _tested_commit(rid, spec.prefix)) if ok else (None, None)


def _verify_wf(
    sha: str, spec: _Spec, *, pull: dict[str, object] | None = None
) -> tuple[str, list[str]]:
    rs: list[str] = []
    try:
        pr = _merged_pr_for(sha) if pull is None else pull
        if not pr:
            return FULL_REQUIRED, ["no merged PR associated with commit"]
        head = pr.get("head")
        hsha = head.get("sha") if isinstance(head, dict) else None
        if not isinstance(hsha, str):
            return FULL_REQUIRED, ["merged PR exposes no head sha"]
        rs.append(f"pr #{pr.get('number')} head {hsha[:12]} merged")
        rid, tested = _latest_gate(hsha, spec)
        if rid is None or tested is None:
            return FULL_REQUIRED, [*rs, f"{spec.gate} missing in {spec.workflow}"]
        rs.append(f"{spec.gate} ok in {spec.workflow} run {rid}")
        tt, mt = _tree_oid(tested), _tree_oid(sha)
        if tt != mt:
            return FULL_REQUIRED, [*rs, f"tree mismatch ({tt[:12]}!={mt[:12]})"]
        rs.append(f"tested tree == main tree ({mt[:12]})")
    except Exception as err:
        return FULL_REQUIRED, [*rs, f"evidence error: {err}"]
    return VERIFIED, rs


def verify(commit_sha: str) -> tuple[str, list[str]]:
    """Return ``(outcome, reasons)`` for ``ci.yml``; doubts resolve to full-required."""
    return _verify_wf(commit_sha, _FAST_SPEC)


def verify_deep(commit_sha: str) -> tuple[str, list[str]]:
    """Return ``(outcome, reasons)`` for ``deep-ci.yml``."""
    return _verify_wf(commit_sha, _DEEP_SPEC)


def resolve_base_sha(commit_sha: str, *, pull: dict[str, object] | None = None) -> str:
    """Resolve comparison base SHA from the merged PR or ``commit~1``."""
    pr = pull
    if pr is None:
        try:
            pr = _merged_pr_for(commit_sha)
        except EvidenceApiError:
            pr = {}
    base = pr.get("base") if isinstance(pr, dict) else None
    if isinstance(base, dict) and _is_sha(base.get("sha")):
        return str(base["sha"])
    if not commit_sha or commit_sha.startswith("-"):
        return ""
    git = shutil.which("git") or "git"
    try:
        cmd = [git, "rev-parse", "--verify", f"{commit_sha}~1"]
        proc = subprocess.run(  # noqa: S603 - fixed git rev-parse
            cmd, capture_output=True, text=True, timeout=15, check=False
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    cand = proc.stdout.strip()
    return cand if proc.returncode == 0 and _is_sha(cand) else ""


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``ci.yml`` and ``deep-ci.yml`` merge evidence check."""
    p = argparse.ArgumentParser(description=__doc__)
    vp = p.add_subparsers(dest="cmd", required=True).add_parser("verify")
    vp.add_argument("--commit", required=True)
    vp.add_argument("--output", type=Path, default=None)
    a = p.parse_args(argv)
    try:
        pull = _merged_pr_for(a.commit)
    except EvidenceApiError:
        pull = None
    fo, fr = _verify_wf(a.commit, _FAST_SPEC, pull=pull)
    do, dr = _verify_wf(a.commit, _DEEP_SPEC, pull=pull)
    bsha = resolve_base_sha(a.commit, pull=pull)
    sys.stdout.write(
        f"fast={fo}: {'; '.join(fr)}\ndeep={do}: {'; '.join(dr)}\nbase_sha={bsha}\n"
    )
    if a.output is not None:
        with a.output.open("a", encoding="utf-8") as fh:
            fh.write(f"outcome={fo}\ndeep_outcome={do}\nbase_sha={bsha}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
