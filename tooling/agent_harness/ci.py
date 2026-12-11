"""GitHub CI selection and fail-closed aggregation using the local scope policy.

#538 双层门禁：阻断合并的快速门（质量/类型/分片/coverage 与 PIT、OpenAPI
红线）与异步深度层（平台/容器/安全全量/系统 E2E/容量慢车道）。深度层红由
merge freeze 兜底：main 上深度层未消红期间快速门拒绝新合并。路径分类与
fail-closed 升级留在本层（turbo 只承担图/缓存事实，对未知路径 fail-open，
兜底职责在此，#526 四条件之一）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from tooling.agent_harness.impact_scope import (
    is_backend_source_path,
    is_web_source_path,
)
from tooling.agent_harness.policy import classify_diff

FAST_JOBS = frozenset(
    {
        "skill-validation",
        "repository-policy",
        "security-quick",
        "backend-types",
        "marker-dump",
        "backend-shards",
        "backend-tests",
        "architecture-harness",
        "api-contract",
        "web-quality",
        "web-build",
    }
)
DEEP_JOBS = frozenset(
    {
        "platform-smoke",
        "container-smoke",
        "system-e2e",
        "backend-capacity",
        "web-prototype",
        "security-full",
    }
)
_ALWAYS = {"repository-policy", "security-quick"}
_FAST_WEB = {"web-quality", "web-build", "api-contract"}
_DEEP_WEB = {"web-prototype", "system-e2e", "security-full"}
_FAST_BACKEND = {
    "backend-types",
    "marker-dump",
    "backend-shards",
    "backend-tests",
    "architecture-harness",
    "api-contract",
}
_DEEP_BACKEND = {"backend-capacity", "system-e2e", "security-full"}
_DEEP_WEB_BUILD_CONSUMERS = frozenset({"system-e2e", "container-smoke"})


def _tiers(paths: Sequence[str], *, full: bool) -> tuple[set[str], set[str]]:
    """Resolve the (fast, deep) job pair a changed scope owes; unknowns go full."""
    level = classify_diff(paths)
    if full:
        return set(FAST_JOBS), set(DEEP_JOBS)
    if level == "skills":
        return _ALWAYS | {"skill-validation"}, set()
    if level in {"docs", "none"}:
        return set(_ALWAYS), set()
    if level == "web" and all(map(is_web_source_path, paths)):
        return _ALWAYS | _FAST_WEB, set(_DEEP_WEB)
    if level in {"backend", "backend-tests"} and all(
        map(is_backend_source_path, paths)
    ):
        return _ALWAYS | _FAST_BACKEND, set(_DEEP_BACKEND)
    # Contracts, toolchain, security, unknown and high-risk paths use all gates.
    return set(FAST_JOBS), set(DEEP_JOBS)


def required_jobs(paths: Sequence[str], *, full: bool = False) -> set[str]:
    """Blocking fast-gate jobs owed by a changed scope; unknowns take the full gate."""
    return _tiers(paths, full=full)[0]


def deep_jobs(paths: Sequence[str], *, full: bool = False) -> set[str]:
    """Async deep-layer jobs for the same scope; red there freezes new merges."""
    return _tiers(paths, full=full)[1]


def _emit(required: set[str], deep: set[str]) -> None:
    full = required == set(FAST_JOBS) and deep == set(DEEP_JOBS)
    needs_deep_web_build = bool(deep & _DEEP_WEB_BUILD_CONSUMERS)
    output = (
        f"required={json.dumps(sorted(required))}\n"
        f"deep={json.dumps(sorted(deep))}\n"
        f"all_deep={json.dumps(sorted(DEEP_JOBS))}\n"
        f"full={str(full).lower()}\n"
        f"needs_deep_web_build={str(needs_deep_web_build).lower()}\n"
    )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(output)
    print(output, end="")


def _diff_paths(base_sha: str, head_sha: str) -> tuple[list[str], bool]:
    """Collect changed paths between commits; fail closed (full=True) on any anomaly."""
    if (
        not base_sha
        or not head_sha
        or base_sha.startswith("-")
        or head_sha.startswith("-")
        or not base_sha.strip("0")
        or not head_sha.strip("0")
    ):
        return [], True
    # Disable rename folding so both sides and both modes are checked.
    proc = subprocess.run(
        [
            "git",
            "diff",
            "--raw",
            "-z",
            "--no-renames",
            base_sha,
            head_sha,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return [], True
    paths: list[str] = []
    full = False
    raw = proc.stdout.split("\0")
    for index in range(0, len(raw) - 1, 2):
        header, path = raw[index : index + 2]
        paths.append(path)
        modes = header.split()[:2]
        if any(mode.lstrip(":") not in {"100644", "000000"} for mode in modes):
            full = True
    return paths, full


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("select",))
    parser.parse_args()
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if event == "push":
        # push 到 main：若快速门同树证据未验证（直接推送、树漂移、或冻结期间经
        # --admin 合入的修复 PR），双层一律回退全量，确保全部冻结车道在 main
        # 复跑并自动解冻。仅当 MAIN_EVIDENCE=verified 时收窄快速门；深度层再按
        # DEEP_EVIDENCE=verified 收窄为 platform-smoke，否则按实际 diff 补跑。
        if os.environ.get("MAIN_EVIDENCE") != "verified":
            _emit(set(FAST_JOBS), set(DEEP_JOBS))
            return 0
        required = set(_ALWAYS)
        if os.environ.get("DEEP_EVIDENCE") == "verified":
            deep = {"platform-smoke"}
        else:
            paths, diff_full = _diff_paths(
                os.environ.get("CHECK_BASE_SHA", "").strip(),
                os.environ.get("GITHUB_SHA", "").strip(),
            )
            if diff_full:
                deep = set(DEEP_JOBS)
            else:
                _, scoped_deep = _tiers(paths, full=False)
                deep = scoped_deep | {"platform-smoke"}
        _emit(required, deep)
        return 0
    if event == "pull_request":
        paths, diff_full = _diff_paths(
            os.environ.get("CHECK_BASE_SHA", "").strip(),
            os.environ.get("GITHUB_SHA", "").strip(),
        )
        required, deep = _tiers(paths, full=diff_full)
        _emit(required, deep)
        return 0
    required, deep = _tiers([], full=True)
    _emit(required, deep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
