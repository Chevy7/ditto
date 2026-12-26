"""Git-visible changes, verification obligations and local telemetry."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GIT_TIMEOUT_SECONDS, _MIN_PKG_TEST_PARTS = 0.5, 3
VALIDATED_DOC_PATHS = frozenset(
    {
        "CONTEXT.md",
        "docs/engineering/agent-harness.md",
        "docs/engineering/toolchain.md",
        "docs/engineering/testing.md",
    }
)


def _csv(text: str, pref: str = "", sfx: str = "") -> tuple[str, ...]:
    return tuple(f"{pref}{item}{sfx}" for item in text.split(","))


_D_APP = "packages/application/src/ditto_application/"
_D_API = "apps/backend/src/ditto_apps/"
_ROOT_GATE_PATHS = frozenset(
    _csv(
        ".gitattributes,tach.toml,ty.tests.toml,.pre-commit-config.yaml,"
        "pnpm-lock.yaml,pnpm-workspace.yaml,package.json,Taskfile.yml,mise.toml,"
        ".node-version,.python-version,.task-version,uv.lock,pyproject.toml"
    )
)
ROOT_GATE_PATHS = _ROOT_GATE_PATHS
_HR_PREFIXES = (
    *_csv("backtest,data,execution,features,portfolio,risk,strategy", "packages/", "/"),
    *_csv("processes,queries", _D_APP, "/"),
    *_csv(
        "_strategy_mappers,account_ledger,account_review,backtest,factor_lab,"
        "instrument_risk,markets,paper,portfolio_,review_cockpit,risk,"
        "screener,signals,strategies,strategy,today",
        f"{_D_API}api/routes/",
    ),
    *_csv(
        "account_ledger,account_review,backtest,factor_lab,markets,paper,"
        "portfolio_,review_cockpit,signals,strategies,strategy,today",
        f"{_D_API}models/",
    ),
)
_HR_EXACT = frozenset(
    (
        *_csv(
            "account_ledger,backtest,ingestion,"
            "manual_attachments,paper_account,paper_session,"
            "quality_check,quality_reconciliation,signals,universe",
            f"{_D_APP}commands/",
            ".py",
        ),
        *_csv(
            "flows/backtest,flows/backtest_attempt,scheduler,subprocess_executor",
            f"{_D_API}jobs/",
            ".py",
        ),
    )
)
CONTRACT_PROVIDER_PATHS = frozenset(
    (".redocly.yaml", *_csv("main,middleware,openapi_contract", _D_API, ".py"))
)
_CONTRACT_PREFIXES = _csv(
    "contracts/,tooling/contracts/,apps/backend/src/ditto_apps/api/,"
    "apps/backend/src/ditto_apps/models/,apps/web/src/api/,apps/web/scripts/gen-api"
)
_STATUS_S = "status --porcelain=v1 -z --untracked-files=all --no-renames --"
_STATUS_ARGS = _STATUS_S.split()
FORBIDDEN_PACKAGE_MANAGER_FILES = frozenset(
    _csv(
        ".npmrc,.pnp.cjs,.pnp.loader.mjs,.pnpmfile.cjs,.yarnrc,.yarnrc.yml,"
        "bun.lock,bun.lockb,bunfig.toml,npm-shrinkwrap.json,package-lock.json,"
        "pnpm-workspace.yml,yarn.lock"
    )
)
FORBIDDEN_PACKAGE_MANAGER_DIRECTORIES = frozenset({".pnpm-store", ".yarn"})
_WALK_EXCLUDED = frozenset({".cache", ".git", ".pixi", ".venv", "node_modules"})


def clean_git_env() -> dict[str, str]:
    """Return environment stripped of GIT_* overrides for isolated git subprocesses."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(cwd: Path | None, *args: str, check: bool = False):
    t = GIT_TIMEOUT_SECONDS
    env = clean_git_env() if cwd is not None else None
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, timeout=t, capture_output=True, check=check
    )


def changed_paths(root: Path) -> list[str]:
    res = _git(root, *_STATUS_ARGS)
    if res.returncode != 0:
        raise RuntimeError(
            res.stderr.decode(errors="replace").strip() or "git status failed"
        )
    paths: list[str] = []
    for raw in res.stdout.split(b"\0"):
        if raw:
            if len(raw) < len(b"XY path") or raw[2:3] != b" ":
                raise RuntimeError("unsupported git status record")
            paths.append(os.fsdecode(raw[3:]))
    return sorted(paths)


def git_root(start: Path | None = None) -> Path:
    out = (
        _git(start, "rev-parse", "--show-toplevel", check=True).stdout.decode().strip()
    )
    return Path(out).resolve()


def is_test(path: str) -> bool:
    return "/tests/" in path or path.startswith("tests/")


def _special_cat(path: str) -> str | None:
    if path in _ROOT_GATE_PATHS or path.startswith(".github/"):
        return "root"
    skill_ext = (".md", ".rst", ".yaml", ".yml", ".toml", ".json", ".txt")
    if (
        path == "AGENTS.md"
        or path.endswith("/AGENTS.md")
        or path in VALIDATED_DOC_PATHS
        or (path.startswith(".agents/skills/") and path.endswith(skill_ext))
    ):
        return "skills"
    if path.startswith((".agents/", "tooling/agent_harness/")):
        return "harness"
    is_doc = path not in ("apps/web/DESIGN.md", "apps/web/PRODUCT.md") and (
        path.endswith((".md", ".rst"))
        or (path.startswith(("docs/", "deploy/")) and path.endswith(".txt"))
    )
    return "docs" if is_doc else None


def path_categories(path: str) -> set[str]:
    if path in _FRONTEND_GATE_PATHS:
        return {"web"}
    if hit := _special_cat(path):
        return {hit}
    cats: set[str] = set()
    if path in CONTRACT_PROVIDER_PATHS or path.startswith(_CONTRACT_PREFIXES):
        cats.add("contract")
    if path in _HR_EXACT or path.startswith(_HR_PREFIXES):
        cats.add("backend-tests" if is_test(path) else "high-risk")
    elif not cats and path.startswith(
        ("packages/", "apps/backend/", "config/", "scripts/")
    ):
        cats.add("backend-tests" if is_test(path) else "backend")
    elif not cats and path.startswith("apps/web/"):
        cats.add("web")
    return cats or {"unknown"}


def is_doc_or_skill_path(path: str) -> bool:
    """Return True iff ``path`` is plain docs or validated skill/guide prose."""
    return path_categories(path) in ({"docs"}, {"skills"})


def is_prose_path(path: str) -> bool:
    return path.endswith((".md", ".rst")) or is_doc_or_skill_path(path)


_FRONTEND_GATE_PATHS = frozenset(
    {
        "tooling/quality/frontend_gates.mjs",
        "tooling/quality/tests/frontend_gates.test.mjs",
    }
)


@dataclass(frozen=True)
class VerificationObligations:
    """Monotonic union of verification obligations owed by a set of changed paths."""

    backend_affected: bool = False
    backend_prod: bool = False
    web_affected: bool = False
    harness_validate: bool = False
    tooling_tests: frozenset[str] = frozenset()
    contract_gate: bool = False
    pit_gate: bool = False
    system_e2e: bool = False
    full_check_escalation: bool = False
    escalation_reasons: tuple[str, ...] = ()
    trigger_paths: tuple[str, ...] = ()

    def union(self, other: VerificationObligations) -> VerificationObligations:
        """Return the monotonic least upper bound of two obligation sets."""
        be = self.backend_affected or other.backend_affected
        web = self.web_affected or other.web_affected
        return VerificationObligations(
            backend_affected=be,
            backend_prod=self.backend_prod or other.backend_prod,
            web_affected=web,
            harness_validate=self.harness_validate or other.harness_validate,
            tooling_tests=self.tooling_tests | other.tooling_tests,
            contract_gate=self.contract_gate or other.contract_gate,
            pit_gate=self.pit_gate or other.pit_gate,
            system_e2e=self.system_e2e or other.system_e2e or (be and web),
            full_check_escalation=(
                self.full_check_escalation or other.full_check_escalation
            ),
            escalation_reasons=tuple(
                sorted(set(self.escalation_reasons) | set(other.escalation_reasons))
            ),
            trigger_paths=tuple(
                sorted(set(self.trigger_paths) | set(other.trigger_paths))
            ),
        )

    def covers(self, other: VerificationObligations) -> bool:
        """Return True iff self satisfies every obligation required by other."""
        return (
            (not other.backend_affected or self.backend_affected)
            and (not other.backend_prod or self.backend_prod)
            and (not other.web_affected or self.web_affected)
            and (not other.harness_validate or self.harness_validate)
            and other.tooling_tests <= self.tooling_tests
            and (not other.contract_gate or self.contract_gate)
            and (not other.pit_gate or self.pit_gate)
            and (not other.system_e2e or self.system_e2e)
            and (not other.full_check_escalation or self.full_check_escalation)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend_affected": self.backend_affected,
            "backend_prod": self.backend_prod,
            "web_affected": self.web_affected,
            "harness_validate": self.harness_validate,
            "tooling_tests": sorted(self.tooling_tests),
            "contract_gate": self.contract_gate,
            "pit_gate": self.pit_gate,
            "system_e2e": self.system_e2e,
            "full_check_escalation": self.full_check_escalation,
            "escalation_reasons": list(self.escalation_reasons),
            "trigger_paths": list(self.trigger_paths),
        }


def _non_plain_mode_reasons(
    paths: Sequence[str], root: Path, *, prose_only: bool = False
) -> tuple[tuple[str, ...], bool]:
    """Return (reasons, git_error) for non-100644 modes or symlinks on ``paths``."""
    targets = [p for p in paths if is_prose_path(p)] if prose_only else list(paths)
    if not targets:
        return (), False
    reasons: set[str] = set()
    for p in targets:
        cand = root / p
        if cand.is_symlink() or (cand.is_file() and cand.stat().st_mode & 0o111):
            reasons.add(f"non-plain file mode or symlink on {p}")
    if not prose_only and not (root / ".git").exists():
        return tuple(sorted(reasons)), False
    res = _git(root, "ls-files", "--stage", "-z", "--", *targets)
    git_err = res.returncode != 0
    if git_err:
        reasons.add("unable to verify git index file modes")
    else:
        for rec in res.stdout.split(b"\0"):
            if rec and not rec.startswith(b"100644 "):
                path_part = rec.split(b"\t", 1)[-1].decode("utf-8", errors="replace")
                reasons.add(f"non-100644 git mode on {path_part}")
    return tuple(sorted(reasons)), git_err


def _escalating_obligations(
    path: str, cats: set[str]
) -> VerificationObligations | None:
    if path.startswith("tests/"):
        return VerificationObligations(
            system_e2e=True,
            full_check_escalation=True,
            escalation_reasons=(f"system/root test path: {path}",),
            trigger_paths=(path,),
        )
    if "root" in cats:
        return VerificationObligations(
            full_check_escalation=True,
            escalation_reasons=(f"root config or workflow path: {path}",),
            trigger_paths=(path,),
        )
    if "harness" in cats:
        return VerificationObligations(
            harness_validate=True,
            full_check_escalation=True,
            escalation_reasons=(f"harness policy/code path: {path}",),
            trigger_paths=(path,),
        )
    if "unknown" in cats:
        return VerificationObligations(
            full_check_escalation=True,
            escalation_reasons=(f"unknown path: {path}",),
            trigger_paths=(path,),
        )
    return None


def _obligations_for_single_path(path: str) -> VerificationObligations:
    if path in _FRONTEND_GATE_PATHS:
        return VerificationObligations(
            web_affected=True,
            tooling_tests=frozenset({"frontend-gates"}),
            trigger_paths=(path,),
        )
    cats = path_categories(path)
    if cats == {"docs"}:
        return VerificationObligations()
    if cats == {"skills"}:
        return VerificationObligations(harness_validate=True, trigger_paths=(path,))
    if esc := _escalating_obligations(path, cats):
        return esc
    is_contract = "contract" in cats
    is_hr = "high-risk" in cats
    is_be_test = "backend-tests" in cats
    is_be_prod = (
        "backend" in cats
        or is_hr
        or (is_contract and path.startswith(("packages/", "apps/backend/")))
    )
    is_web = "web" in cats or (is_contract and path.startswith("apps/web/"))
    return VerificationObligations(
        backend_affected=is_be_prod or is_be_test,
        backend_prod=is_be_prod,
        web_affected=is_web,
        contract_gate=is_contract,
        pit_gate=is_hr,
        system_e2e=is_contract,
        trigger_paths=(path,),
    )


def compute_obligations(
    paths: Sequence[str], *, root: Path | None = None
) -> VerificationObligations:
    """Compute monotonic verification obligations as union across all paths."""
    acc = VerificationObligations()
    for p in paths:
        acc = acc.union(_obligations_for_single_path(p))
    if root is not None:
        mode_reasons, _ = _non_plain_mode_reasons(paths, root, prose_only=False)
        if mode_reasons:
            acc = acc.union(
                VerificationObligations(
                    full_check_escalation=True,
                    escalation_reasons=mode_reasons,
                )
            )
    return acc


def path_classes(paths: Sequence[str], *, root: Path | None = None) -> set[str]:
    classes = {c for p in paths for c in path_categories(p)}
    if root is not None:
        reasons, git_err = _non_plain_mode_reasons(paths, root, prose_only=True)
        if git_err:
            classes.add("unknown")
        elif reasons:
            classes.add("root")
    return classes


_BACKEND_DIFF_CLASSES = frozenset({"contract", "high-risk", "backend", "backend-tests"})


def _classify_backend_diff(nd: set[str]) -> str | None:
    if not (nd <= _BACKEND_DIFF_CLASSES):
        return None
    if {"contract", "high-risk"} <= nd:
        return "contract-high-risk"
    if "contract" in nd:
        return "contract"
    if "high-risk" in nd:
        return "high-risk"
    return "backend" if "backend" in nd else "backend-tests"


def classify_diff(paths: Sequence[str], *, root: Path | None = None) -> str:
    if not paths:
        return "none"
    nd = path_classes(paths, root=root) - {"docs"}
    if not nd:
        res = "docs"
    elif nd == {"skills"}:
        res = "skills"
    elif nd == {"harness"}:
        res = "harness"
    elif "unknown" in nd:
        res = "unknown"
    elif "root" in nd or ("harness" in nd and len(nd) > 1):
        res = "root"
    else:
        # Plain 100644 skills/AGENTS.md/validated docs compose monotonically with code
        # scopes (adding harness-validate) without forcing full-stack root escalation.
        core = nd - {"skills"}
        if "web" in core and core != {"web"}:
            res = "cross-stack"
        elif backend := _classify_backend_diff(core):
            res = backend
        else:
            res = next(iter(core)) if len(core) == 1 else "cross-stack"
    return res


def test_owner(path: str) -> str | None:
    p = Path(path).parts
    if len(p) >= _MIN_PKG_TEST_PARTS and p[0] == "packages" and p[2] == "tests":
        return f"packages/{p[1]}/tests"
    if p[:3] == ("apps", "backend", "tests"):
        return "apps/backend/tests"
    return "tests" if p and p[0] == "tests" else None


def _nul_paths(root: Path, *args: str) -> set[str] | None:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=root,
            env=clean_git_env(),
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    return (
        {os.fsdecode(r) for r in res.stdout.split(b"\0") if r}
        if res.returncode == 0
        else None
    )


def repository_paths(root: Path) -> set[str]:
    idx = _nul_paths(root, "ls-files", "--cached", "-z", "--")
    un = _nul_paths(root, "ls-files", "--others", "--exclude-standard", "-z", "--")
    if idx is not None and un is not None:
        return idx | {p for p in un if (root / p).is_file() or (root / p).is_symlink()}
    out: set[str] = set()
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _WALK_EXCLUDED]
        base = Path(cur)
        out.update((base / f).relative_to(root).as_posix() for f in files)
    return out


def is_forbidden_package_manager_path(path: str) -> bool:
    parts = Path(path).parts
    if not parts:
        return False
    name = parts[-1]
    return (
        (name in {"pnpm-lock.yaml", "pnpm-workspace.yaml"} and len(parts) > 1)
        or name in FORBIDDEN_PACKAGE_MANAGER_FILES
        or bool(FORBIDDEN_PACKAGE_MANAGER_DIRECTORIES.intersection(parts))
    )


def policy_liveness_targets() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (exact_files, prefixes) referenced by high-risk/root/contract policy."""
    ex = tuple(
        sorted(
            _ROOT_GATE_PATHS
            | _HR_EXACT
            | CONTRACT_PROVIDER_PATHS
            | _FRONTEND_GATE_PATHS
        )
    )
    return ex, tuple(sorted((*_HR_PREFIXES, *_CONTRACT_PREFIXES)))


def forbidden_package_manager_paths(root: Path) -> tuple[str, ...]:
    ps = repository_paths(root)
    return tuple(sorted(p for p in ps if is_forbidden_package_manager_path(p)))


TELEMETRY_REL = ".cache/ditto-agent-harness/telemetry.jsonl"
_TEL_K = frozenset(
    _csv(
        "candidate_frozen_at,command,dirty,duration_ms,event,"
        "evidence_ready_at,failed_stage,first_actionable_at,"
        "first_actionable_ms,head_sha,outcome,rule,"
        "selected_count,selection_ratio,source,stage_durations_ms,total_tests"
    )
)


def _compact_lines(lines: list[str], max_lines: int, max_bytes: int) -> list[str]:
    limit = max(1, max_lines // 2) if max_lines > 0 else len(lines)
    kept, used = [], 0
    for raw in reversed(lines):
        size = len(raw.encode("utf-8")) + 1
        if kept and (len(kept) >= limit or used + size > max_bytes):
            break
        if size > max_bytes:
            continue
        kept.append(raw)
        used += size
    kept.reverse()
    return kept


def record_telemetry(
    root: Path, entry: dict[str, Any], *, max_lines: int = 400, max_bytes: int = 131_072
) -> None:
    """Append one sanitized local-only telemetry event with locked compaction."""
    if os.environ.get("DITTO_HARNESS_TELEMETRY") == "0":
        return
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    record.update({k: entry[k] for k in sorted(_TEL_K) if entry.get(k) is not None})
    path = root / TELEMETRY_REL
    try:
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
            lines = path.read_text("utf-8", errors="ignore").splitlines()
            if path.stat().st_size > max_bytes or (0 < max_lines < len(lines)):
                kept = _compact_lines(lines, max_lines, max_bytes)
                tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
                tmp.write_text(("\n".join(kept) + "\n") if kept else "", "utf-8")
                tmp.replace(path)
    except (OSError, ValueError, TypeError):
        return
