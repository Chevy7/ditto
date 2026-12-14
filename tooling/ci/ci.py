"""GitHub CI two-tier job selection (pure stdlib; runs before .venv setup)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from tooling.agent_harness.policy import classify_diff

_FAST_CSV = (
    "skill-validation,repository-policy,security-quick,backend-types,"
    "marker-dump,backend-shards,backend-tests,architecture-harness,"
    "api-contract,web-quality,web-build"
)
_DEEP_CSV = "platform-smoke,container-smoke,system-e2e,backend-capacity,security-full"
FAST_JOBS = frozenset(_FAST_CSV.split(","))
DEEP_JOBS = frozenset(_DEEP_CSV.split(","))
_ALWAYS = {"repository-policy", "security-quick"}
_FAST_WEB = {"web-quality", "web-build", "api-contract"}
_DEEP_WEB = {"system-e2e", "security-full"}
_FAST_BE_CSV = (
    "backend-types,marker-dump,backend-shards,backend-tests,"
    "architecture-harness,api-contract"
)
_FAST_BACKEND = set(_FAST_BE_CSV.split(","))
_DEEP_BACKEND = {"backend-capacity", "system-e2e", "security-full"}
_DEEP_WEB_CONSUMERS = frozenset({"system-e2e", "container-smoke"})
_BACKEND_PATH_MIN_PARTS = 4


def is_web_source_path(path: str) -> bool:
    """Return True for apps/web/ source paths that stay inside Web-only scope."""
    return path.startswith(
        ("apps/web/src/", "apps/web/design/")
    ) and not path.startswith("apps/web/src/api/")


def is_backend_source_path(path: str) -> bool:
    """Return True for backend capability src/tests paths outside root/manifests."""
    ps = Path(path).parts
    return (
        len(ps) >= _BACKEND_PATH_MIN_PARTS
        and ps[2] in {"src", "tests"}
        and (ps[0] == "packages" or ps[:2] == ("apps", "backend"))
    )


def _tiers(paths: Sequence[str], *, full: bool) -> tuple[set[str], set[str]]:
    if full:
        return set(FAST_JOBS), set(DEEP_JOBS)
    level = classify_diff(paths)
    if level == "skills":
        return _ALWAYS | {"skill-validation"}, set()
    if level in {"docs", "none"}:
        return set(_ALWAYS), set()
    if level == "web" and all(is_web_source_path(p) for p in paths):
        return _ALWAYS | _FAST_WEB, set(_DEEP_WEB)
    if level in {"backend", "backend-tests"} and all(
        is_backend_source_path(p) for p in paths
    ):
        return _ALWAYS | _FAST_BACKEND, set(_DEEP_BACKEND)
    return set(FAST_JOBS), set(DEEP_JOBS)


def required_jobs(paths: Sequence[str], *, full: bool = False) -> set[str]:
    """Blocking fast-gate jobs owed by a changed scope; unknowns take full gate."""
    return _tiers(paths, full=full)[0]


def deep_jobs(paths: Sequence[str], *, full: bool = False) -> set[str]:
    """Async deep-layer jobs for the same scope."""
    return _tiers(paths, full=full)[1]


def _emit(required: set[str], deep: set[str]) -> None:
    full = required == set(FAST_JOBS) and deep == set(DEEP_JOBS)
    needs_web = bool(deep & _DEEP_WEB_CONSUMERS)
    out = (
        f"required={json.dumps(sorted(required))}\ndeep={json.dumps(sorted(deep))}\n"
        f"all_deep={json.dumps(sorted(DEEP_JOBS))}\nfull={str(full).lower()}\n"
        f"needs_deep_web_build={str(needs_web).lower()}\n"
    )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as fh:
        fh.write(out)
    sys.stdout.write(out)


def _diff_paths(base_sha: str, head_sha: str) -> tuple[list[str], bool]:
    bad = any(
        not s or s.startswith("-") or not s.strip("0") for s in (base_sha, head_sha)
    )
    if bad:
        return [], True
    git = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603 - fixed git diff command
        [git, "diff", "--raw", "-z", "--no-renames", base_sha, head_sha],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return [], True
    paths, full, raw = [], False, proc.stdout.split("\0")
    for idx in range(0, len(raw) - 1, 2):
        hdr, path = raw[idx : idx + 2]
        paths.append(path)
        if any(m.lstrip(":") not in {"100644", "000000"} for m in hdr.split()[:2]):
            full = True
    return paths, full


def main() -> int:
    """Emit selected fast/deep CI jobs to GITHUB_OUTPUT."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("select",))
    p.parse_args()
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    base_sha = os.environ.get("CHECK_BASE_SHA", "").strip()
    head_sha = os.environ.get("GITHUB_SHA", "").strip()
    if event == "push":
        if os.environ.get("MAIN_EVIDENCE") != "verified":
            _emit(set(FAST_JOBS), set(DEEP_JOBS))
            return 0
        deep: set[str] = {"platform-smoke"}
        if os.environ.get("DEEP_EVIDENCE") != "verified":
            paths, diff_full = _diff_paths(base_sha, head_sha)
            deep = set(DEEP_JOBS) if diff_full else _tiers(paths, full=False)[1] | deep
        _emit(set(_ALWAYS), deep)
        return 0
    if event == "pull_request":
        paths, diff_full = _diff_paths(base_sha, head_sha)
        _emit(*_tiers(paths, full=diff_full))
        return 0
    _emit(set(FAST_JOBS), set(DEEP_JOBS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
