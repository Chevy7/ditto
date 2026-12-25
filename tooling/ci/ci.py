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

from tooling.agent_harness.policy import (
    CONTRACT_PROVIDER_PATHS,
    classify_diff,
    clean_git_env,
    compute_obligations,
    is_doc_or_skill_path,
)

_FAST_CSV = (
    "skill-validation,repository-policy,security-quick,backend-types,"
    "marker-dump,golden-snapshot,backend-shards,backend-tests,architecture-harness,"
    "api-contract,web-shards,web-quality,web-build"
)
_DEEP_CSV = "platform-smoke,container-smoke,system-e2e,backend-capacity,security-full"
FAST_JOBS = frozenset(_FAST_CSV.split(","))
DEEP_JOBS = frozenset(_DEEP_CSV.split(","))
ALL_CODEQL_LANGUAGES = ("actions", "javascript-typescript", "python")
_LINUX_FULL_DEEP = DEEP_JOBS - {"platform-smoke"}
_MACOS_EVENTS = frozenset({"schedule", "workflow_dispatch"})
_ALWAYS = {"repository-policy", "security-quick"}
_FAST_WEB = {"web-shards", "web-quality", "web-build", "api-contract"}
_DEEP_WEB = {"system-e2e", "security-full"}
_FAST_BE_CSV = (
    "backend-types,marker-dump,golden-snapshot,backend-shards,backend-tests,"
    "architecture-harness,api-contract"
)
_FAST_BACKEND = set(_FAST_BE_CSV.split(","))
_DEEP_BACKEND = {"system-e2e", "backend-capacity", "security-full"}
_DEEP_WEB_CONSUMERS = frozenset({"system-e2e", "container-smoke"})
_BACKEND_CONTAINER_ENTRYPOINTS = CONTRACT_PROVIDER_PATHS | frozenset(
    {"apps/backend/src/ditto_apps/api/static_web.py"}
)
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


def _tiers(
    paths: Sequence[str], *, full: bool, event: str = "pull_request"
) -> tuple[set[str], set[str], tuple[str, ...]]:
    full_deep: set[str] = set(DEEP_JOBS if event in _MACOS_EVENTS else _LINUX_FULL_DEEP)
    if full or event == "schedule":
        return set(FAST_JOBS), full_deep, ALL_CODEQL_LANGUAGES
    ob = compute_obligations(paths)
    level = classify_diff(paths)
    skill_job = {"skill-validation"} if ob.harness_validate else set()
    if level == "skills":
        return _ALWAYS | {"skill-validation"}, set(), ()
    if level in {"docs", "none"}:
        return set(_ALWAYS), set(), ()
    if (
        not ob.full_check_escalation
        and level == "web"
        and all(is_web_source_path(p) or is_doc_or_skill_path(p) for p in paths)
    ):
        return (
            _ALWAYS | _FAST_WEB | skill_job,
            set(_DEEP_WEB),
            ("javascript-typescript",),
        )
    # Split backend-high-risk & pure backend routes/models from fullstack changes:
    # run full backend + PIT + golden-snapshot + api-contract + system-e2e +
    # parallel backend-capacity, skipping web/container-smoke (adding
    # skill-validation only if AGENTS.md/skills changed) and narrowing CodeQL
    # to Python. Keep ASGI/middleware/static-web entrypoints on full.
    if (
        not ob.full_check_escalation
        and level
        in {
            "backend",
            "backend-tests",
            "high-risk",
            "contract",
            "contract-high-risk",
        }
        and all(
            (is_backend_source_path(p) and p not in _BACKEND_CONTAINER_ENTRYPOINTS)
            or is_doc_or_skill_path(p)
            for p in paths
        )
    ):
        return _ALWAYS | _FAST_BACKEND | skill_job, set(_DEEP_BACKEND), ("python",)
    return set(FAST_JOBS), full_deep, ALL_CODEQL_LANGUAGES


def required_jobs(paths: Sequence[str], *, full: bool = False) -> set[str]:
    """Blocking fast-gate jobs owed by a changed scope; unknowns take full gate."""
    return _tiers(paths, full=full)[0]


def deep_jobs(
    paths: Sequence[str], *, full: bool = False, event: str = "pull_request"
) -> set[str]:
    """Async deep-layer jobs for the same scope (macOS only on schedule/dispatch)."""
    return _tiers(paths, full=full, event=event)[1]


def codeql_languages(
    paths: Sequence[str], *, full: bool = False, event: str = "pull_request"
) -> tuple[str, ...]:
    """CodeQL languages owed by a changed scope; unknowns/schedule run all three."""
    return _tiers(paths, full=full, event=event)[2]


def _emit(required: set[str], deep: set[str], *, codeql_langs: Sequence[str]) -> None:
    full = required == set(FAST_JOBS) and (
        deep == set(DEEP_JOBS) or deep == set(_LINUX_FULL_DEEP)
    )
    needs_web = bool(deep & _DEEP_WEB_CONSUMERS)
    if "security-full" in deep:
        langs = (
            sorted(set(codeql_langs)) if codeql_langs else list(ALL_CODEQL_LANGUAGES)
        )
    else:
        langs = []
    out = (
        f"required={json.dumps(sorted(required))}\ndeep={json.dumps(sorted(deep))}\n"
        f"all_deep={json.dumps(sorted(DEEP_JOBS))}\nfull={str(full).lower()}\n"
        f"needs_deep_web_build={str(needs_web).lower()}\n"
        f"codeql_languages={json.dumps(langs)}\n"
    )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as fh:
        fh.write(out)
    sys.stdout.write(out)


def diff_paths_with_modes(
    base_sha: str, head_sha: str, *, cwd: Path | None = None
) -> tuple[list[str], bool]:
    """Return ``(changed_paths, force_full)`` from ``git diff --raw -z``."""
    bad = any(
        not s or s.startswith("-") or not s.strip("0") for s in (base_sha, head_sha)
    )
    if bad:
        return [], True
    git = shutil.which("git") or "git"
    try:
        proc = subprocess.run(  # noqa: S603 - fixed git diff command
            [git, "diff", "--raw", "-z", "--no-renames", base_sha, head_sha],
            cwd=cwd,
            env=clean_git_env() if cwd is not None else None,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return [], True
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
            _emit(
                set(FAST_JOBS),
                set(_LINUX_FULL_DEEP),
                codeql_langs=ALL_CODEQL_LANGUAGES,
            )
            return 0
        paths, diff_full = diff_paths_with_modes(base_sha, head_sha)
        if not diff_full and paths and classify_diff(paths) in {"docs", "skills"}:
            _emit(set(_ALWAYS), set(), codeql_langs=())
            return 0
        if os.environ.get("DEEP_EVIDENCE") == "verified":
            _emit(set(_ALWAYS), set(), codeql_langs=())
            return 0
        _, sel_deep, langs = _tiers(paths, full=diff_full, event="push")
        _emit(set(_ALWAYS), sel_deep, codeql_langs=langs)
        return 0
    if event == "pull_request":
        paths, diff_full = diff_paths_with_modes(base_sha, head_sha)
        req, deep, langs = _tiers(paths, full=diff_full, event="pull_request")
        _emit(req, deep, codeql_langs=langs)
        return 0
    _emit(set(FAST_JOBS), set(DEEP_JOBS), codeql_langs=ALL_CODEQL_LANGUAGES)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
