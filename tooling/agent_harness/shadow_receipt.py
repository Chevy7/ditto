"""
Shadow-only closed-input verification receipt observer.

Records theoretical per-step hits, net critical-path savings, and any
shadow-hit vs real-execution discrepancy into gitignored local cache
``.cache/ditto-agent-harness/shadow_receipts.jsonl``.

Hard invariants:
- ``EXECUTION_SKIP_ENABLED`` is permanently ``False`` during observation;
  this module NEVER skips real verification execution.
- Remote CI (any non-empty ``CI`` / ``GITHUB_ACTIONS``) never reads or writes
  local receipts.
- Any shadow-hit false positive or corrupt persisted state permanently
  invalidates the scheme via a dedicated durable sentinel file.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tooling.agent_harness import impact_scope
from tooling.agent_harness import policy as pm

SCHEMA = "ditto.shadow-receipt.v1"
EXECUTION_SKIP_ENABLED: bool = False
PROMOTION_MIN_CANDIDATES: int = 30
_MAX_LOG_BYTES = 1_000_000
_KEEP_TAIL_LINES = 500
_MAX_STORED_RECEIPTS = 128
_LOCK_TIMEOUT_SECONDS = 2.0
_LOCK_POLL_SECONDS = 0.02
_CACHE_REL = Path(".cache/ditto-agent-harness")
_STATE_FILE = "shadow_receipt_state.json"
_LOG_FILE = "shadow_receipts.jsonl"
_LOCK_FILE = "shadow_receipts.lock"
_INVALIDATED_FILE = "shadow_receipt_invalidated.json"
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

# Repo-relative skipped directories (never blanket-prune domain dirs like
# ``packages/data/src/ditto_data/coverage``).
_SKIP_REL_DIRS = frozenset(
    {
        ".cache",
        ".git",
        ".mypy_cache",
        ".pixi",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "apps/web/.cache",
        "apps/web/.tanstack",
        "apps/web/.vite",
        "apps/web/.vitest-manifests",
        "apps/web/.vitest-reports",
        "apps/web/coverage",
        "apps/web/dist",
        "apps/web/node_modules",
        "apps/web/test-results",
        "build",
        "htmlcov",
        "node_modules",
    }
)
_SKIP_ANYWHERE_DIRS = frozenset({"__pycache__"})

_SHARED_ASSET_ROOTS = ("contracts", "config", "deploy")
_LEGACY_PRESENCE_PATHS = (
    "CLAUDE.md",
    ".claude",
    ".factory",
    *sorted(pm.FORBIDDEN_PACKAGE_MANAGER_FILES),
    *sorted(pm.FORBIDDEN_PACKAGE_MANAGER_DIRECTORIES),
)
_SKILL_FIXED_FILES = (
    ".codex/hooks.json",
    ".knowledge-policy.toml",
    ".zcode/config.json",
    "AGENTS.md",
    "apps/backend/AGENTS.md",
    "apps/web/AGENTS.md",
    "apps/web/DESIGN.md",
    "apps/web/PRODUCT.md",
    "apps/web/package.json",
    "contracts/AGENTS.md",
    "contracts/openapi/v1.json",
    *sorted(pm.VALIDATED_DOC_PATHS),
)
_ENV_EXACT_KEYS = frozenset(
    {
        "ENVIRONMENT",
        "LANG",
        "LC_ALL",
        "MARKER_DUMP",
        "MKL_NUM_THREADS",
        "NODE_ENV",
        "NODE_OPTIONS",
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "PATH",
        "POLARS_MAX_THREADS",
        "PYTEST_ADDOPTS",
        "PYTHONHASHSEED",
        "PYTHONUTF8",
        "PYTHON_KEYRING_BACKEND",
        "PYTHONPATH",
        "TZ",
    }
)
_ENV_PREFIXES = ("DITTO_", "PLAYWRIGHT_", "UV_", "VITE_")
_OBSERVER_TOGGLE_ENV = frozenset(
    {
        "DITTO_HARNESS_SHADOW_RECEIPTS",
        "DITTO_HARNESS_TELEMETRY",
        "DITTO_VERIFICATION_FROZEN_PATHS",
    }
)
_MUTABLE_DIST_REL_PATHS = frozenset({"apps/web/dist/ditto-runtime-config.json"})
_TOOL_PROBES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("uv", ("--version",)),
    ("node", ("--version",)),
    ("pnpm", ("--version",)),
    ("task", ("--version",)),
)
_TOOL_VERSION_CACHE: dict[tuple[str, int, int], str] = {}

StepSpec = tuple[str, tuple[str, ...], str]


@dataclass(frozen=True, slots=True)
class ShadowRecord:
    """Single shadow-mode verification observation (never skips real execution)."""

    schema: str
    recorded_at: str
    scope: str
    domain: str
    command_key: str
    verdict: str
    miss_reason: str
    predicted_hit: bool
    actual_ok: bool
    discrepancy: bool
    duration_ms: int
    hashing_overhead_ms: int
    potential_saved_ms: int
    net_critical_path_saved_ms: int
    step_hits: tuple[str, ...]
    code_digest: str | None
    pre_digest: str | None
    post_digest: str | None
    head_sha: str | None
    dirty: bool | None
    execution_skipped: bool = False


@dataclass(frozen=True, slots=True)
class _DigestPair:
    input_digest: str
    code_digest: str


@dataclass(frozen=True, slots=True)
class _EvalContext:
    begin_prior_digest: str | None
    begin_invalidated: bool
    begin_corrupt: bool
    corrupt_state: bool
    invalidated_now: bool
    command_key: str
    scope: str
    domain: str
    step_labels: tuple[str, ...]
    code_digest: str | None
    pre_digest: str | None
    post_digest: str | None
    ok: bool
    completed: bool
    escalated: bool
    duration_ms: int
    hashing_overhead_ms: int
    head_sha: str | None
    dirty: bool | None
    now_iso: str


def is_shadow_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return False in remote CI (any non-empty CI var) or when disabled locally."""
    src = os.environ if env is None else env
    if src.get("CI", "").strip() or src.get("GITHUB_ACTIONS", "").strip():
        return False
    return src.get("DITTO_HARNESS_SHADOW_RECEIPTS", "1").strip().lower() not in {
        "0",
        "false",
        "off",
        "no",
    }


def domains_for_steps(scope: str, steps: Sequence[StepSpec] = ()) -> tuple[str, ...]:
    """Derive closed input domains from actual executed step commands + scope."""
    domains: set[str] = set()
    if scope == "web":
        domains.add("web")
    elif scope in {"backend", "backend-tests", "high-risk"}:
        domains.add("backend")
    elif scope == "skills":
        domains.add("skills")
    else:
        domains.update({"backend", "web", "skills", "repo"})

    for label, cmd, directory in steps:
        joined = " ".join((label, directory, *cmd))
        if any(tok in joined for tok in ("harness-validate", "validate.py")):
            domains.add("skills")
        if any(
            tok in joined
            for tok in ("web-", "pnpm", "vitest", "tsc", "routes:check", "apps/web")
        ):
            domains.add("web")
        if any(
            tok in joined
            for tok in (
                "check-static",
                "check-tests",
                "harness-check",
                "test-system",
                "contract-",
                "tooling-test",
                "platform-manifest",
            )
        ) or (cmd[:2] == ("task", "check")):
            domains.update({"backend", "web", "skills", "repo"})
    return tuple(sorted(domains))


def canonical_command_key(event: str, scope: str, steps: Sequence[StepSpec]) -> str:
    """Hash exact step commands/args/cwds so distinct subsets never alias."""
    payload = [
        {"label": lbl, "cmd": list(cmd), "dir": directory}
        for lbl, cmd, directory in steps
    ]
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return f"{event}:{scope}:{digest}"


def _utc_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _clock_triple(today: str | None) -> str:
    if isinstance(today, str) and today.strip():
        d = today.strip()
        return f"{d}|{d}|{d}"
    now_local = datetime.now().astimezone()
    now_utc = now_local.astimezone(UTC)
    now_cn = now_local.astimezone(_SHANGHAI_TZ)
    return (
        f"{now_local.date().isoformat()}|"
        f"{now_utc.date().isoformat()}|"
        f"{now_cn.date().isoformat()}"
    )


def _probe_tool_version(name: str, args: Sequence[str], path_env: str) -> str:
    exe = shutil.which(name, path=path_env) if path_env else shutil.which(name)
    if not exe:
        return f"{name}=missing"
    try:
        st = Path(exe).stat()
    except OSError:
        return f"{name}=unstat"
    cache_key = (exe, st.st_mtime_ns, st.st_size)
    if cached := _TOOL_VERSION_CACHE.get(cache_key):
        return cached
    try:
        proc = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        ver = (proc.stdout or proc.stderr or "").strip().splitlines()[:1]
        val = f"{name}={ver[0][:80] if ver else 'unknown'}"
    except (OSError, subprocess.SubprocessError):
        val = f"{name}=error"
    _TOOL_VERSION_CACHE[cache_key] = val
    return val


def _toolchain_signature(env: Mapping[str, str]) -> str:
    path_env = env.get("PATH", "")
    parts = [
        f"platform={sys.platform}",
        f"arch={platform.machine()}",
        f"py={sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        *(_probe_tool_version(n, a, path_env) for n, a in _TOOL_PROBES),
    ]
    return "|".join(parts)


def _feed_symlink(hasher: Any, path: Path) -> bool:
    link_bytes = os.fsencode(path.readlink())
    hasher.update(
        b"L:" + str(len(link_bytes)).encode("ascii") + b"\0" + link_bytes + b"\0"
    )
    try:
        tgt_st = path.stat()
    except OSError:
        return False
    if not stat.S_ISREG(tgt_st.st_mode):
        return False
    data = path.read_bytes()
    hasher.update(b"F:" + str(len(data)).encode("ascii") + b"\0" + data + b"\0")
    return True


def _feed_path(hasher: Any, rel: str, path: Path) -> bool:
    """Hash path identity, mode, symlink target, and length-framed bytes."""
    rel_bytes = os.fsencode(rel)
    hasher.update(
        b"P:" + str(len(rel_bytes)).encode("ascii") + b"\0" + rel_bytes + b"\0"
    )
    try:
        st = path.lstat()
    except FileNotFoundError:
        hasher.update(b"M\0")
        return True
    mode_bits = f"{stat.S_IFMT(st.st_mode):o}:{stat.S_IMODE(st.st_mode):o}"
    hasher.update(mode_bits.encode("ascii") + b"\0")
    if stat.S_ISLNK(st.st_mode):
        return _feed_symlink(hasher, path)
    if stat.S_ISREG(st.st_mode):
        data = path.read_bytes()
        hasher.update(b"F:" + str(len(data)).encode("ascii") + b"\0" + data + b"\0")
        return True
    if stat.S_ISDIR(st.st_mode):
        hasher.update(b"D\0")
        return True
    return False


def _walk_one_tree(
    root: Path, base: Path, *, skip_py: bool, skip_rel_dirs: frozenset[str]
) -> tuple[list[tuple[str, Path]], bool]:
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        cur = Path(dirpath)
        kept: list[str] = []
        for dname in sorted(dirnames):
            dpath = cur / dname
            drel = dpath.relative_to(root).as_posix()
            if dname in _SKIP_ANYWHERE_DIRS or drel in skip_rel_dirs:
                continue
            if dpath.is_symlink():
                return [], False
            kept.append(dname)
        dirnames[:] = kept
        for fname in sorted(filenames):
            if skip_py and fname.endswith(".py"):
                continue
            full = cur / fname
            found.append((full.relative_to(root).as_posix(), full))
    return found, True


def _walk_sorted_files(
    root: Path,
    subdirs: Sequence[str],
    *,
    skip_py: bool = False,
    skip_rel_dirs: frozenset[str] = _SKIP_REL_DIRS,
) -> tuple[list[tuple[str, Path]], bool]:
    """Return sorted ``(rel, path)`` entries and False if any symlink dir exists."""
    found: list[tuple[str, Path]] = []
    for sub in subdirs:
        base = root / sub
        if base.is_symlink():
            return [], False
        if not base.exists():
            continue
        if base.is_file():
            found.append((base.relative_to(root).as_posix(), base))
            continue
        items, clean = _walk_one_tree(
            root, base, skip_py=skip_py, skip_rel_dirs=skip_rel_dirs
        )
        if not clean:
            return [], False
        found.extend(items)
    return sorted(found, key=lambda item: item[0]), True


def _feed_walk(
    root: Path,
    subdirs: Sequence[str],
    hasher: Any,
    *,
    skip_py: bool = False,
    skip_rel_dirs: frozenset[str] = _SKIP_REL_DIRS,
    skip_rel_files: frozenset[str] = frozenset(),
) -> bool:
    entries, clean = _walk_sorted_files(
        root, subdirs, skip_py=skip_py, skip_rel_dirs=skip_rel_dirs
    )
    if not clean:
        return False
    for rel, full in entries:
        if rel in skip_rel_files:
            if full.is_symlink():
                return False
            continue
        if not _feed_path(hasher, rel, full):
            return False
    return True


def _hash_env_allowlist(hasher: Any, env: Mapping[str, str]) -> None:
    selected: list[tuple[str, str]] = []
    for key in sorted(env):
        if key in _OBSERVER_TOGGLE_ENV:
            continue
        if key in _ENV_EXACT_KEYS or key.startswith(_ENV_PREFIXES):
            selected.append((key, env[key]))
    hasher.update(b"ENV\0")
    for key, val in selected:
        kb = os.fsencode(key)
        vb = os.fsencode(val)
        hasher.update(
            str(len(kb)).encode("ascii")
            + b":"
            + kb
            + b"="
            + str(len(vb)).encode("ascii")
            + b":"
            + vb
            + b"\0"
        )


def _hash_root_and_presence(root: Path, hasher: Any) -> bool:
    root_files = sorted(
        {
            *pm.ROOT_GATE_PATHS,
            ".knowledge-policy.toml",
            ".redocly.yaml",
            "AGENTS.md",
            "CONTEXT.md",
        }
    )
    for rel in root_files:
        if not _feed_path(hasher, rel, root / rel):
            return False
    # Catch untracked root-level .py files scanned by `ruff check .`.
    root_py = sorted(
        (p.name, p)
        for p in root.iterdir()
        if p.name.endswith(".py") and (p.is_file() or p.is_symlink())
    )
    for rel, full in root_py:
        if not _feed_path(hasher, rel, full):
            return False
    for rel in _LEGACY_PRESENCE_PATHS:
        target = root / rel
        exists = "1" if (target.exists() or target.is_symlink()) else "0"
        hasher.update(os.fsencode(f"LEG:{rel}={exists}") + b"\0")
    return True


def _hash_backend_inputs(root: Path, hasher: Any) -> bool:
    py_fp = impact_scope.compute_graph_fingerprint(root)
    if py_fp is None:
        return False
    hasher.update(b"PY_GRAPH\0" + py_fp.encode("ascii") + b"\0")
    return _feed_walk(
        root, impact_scope.SCAN_ROOTS, hasher, skip_py=True
    ) and _feed_walk(root, _SHARED_ASSET_ROOTS, hasher, skip_py=False)


def _hash_web_inputs(
    root: Path, hasher: Any, *, include_shared: bool, reuse_dist: bool
) -> bool:
    if include_shared:
        if not _feed_path(
            hasher, "tooling/dev/toolchain.py", root / "tooling/dev/toolchain.py"
        ):
            return False
        if not _feed_walk(root, ("contracts", "tooling/quality"), hasher):
            return False
    if not _feed_walk(root, ("apps/web",), hasher):
        return False
    if reuse_dist:
        dist_skip = _SKIP_REL_DIRS - {"apps/web/dist"}
        if not _feed_walk(
            root,
            ("apps/web/dist",),
            hasher,
            skip_rel_dirs=dist_skip,
            skip_rel_files=_MUTABLE_DIST_REL_PATHS,
        ):
            return False
    return True


def _hash_skills_inputs(root: Path, hasher: Any) -> bool:
    for rel in _SKILL_FIXED_FILES:
        if not _feed_path(hasher, rel, root / rel):
            return False
    for p in sorted((root / "packages").glob("*/AGENTS.md")):
        if not _feed_path(hasher, p.relative_to(root).as_posix(), p):
            return False
    nested_pyproj = sorted(
        (
            *(root / "packages").glob("*/pyproject.toml"),
            root / "apps/backend/pyproject.toml",
        )
    )
    for p in nested_pyproj:
        if (p.exists() or p.is_symlink()) and not _feed_path(
            hasher, p.relative_to(root).as_posix(), p
        ):
            return False
    return _feed_walk(
        root, (".agents", ".codex", ".zcode", "docs", "tooling/agent_harness"), hasher
    )


def _hash_repo_inputs(root: Path, hasher: Any) -> bool:
    return _feed_walk(root, (".github", "docs"), hasher)


def _hash_selected_domains(
    root: Path, domain_set: set[str], hasher: Any, *, reuse_dist: bool
) -> bool:
    return (
        _hash_root_and_presence(root, hasher)
        and ("backend" not in domain_set or _hash_backend_inputs(root, hasher))
        and (
            "web" not in domain_set
            or _hash_web_inputs(
                root,
                hasher,
                include_shared=("backend" not in domain_set),
                reuse_dist=reuse_dist,
            )
        )
        and ("skills" not in domain_set or _hash_skills_inputs(root, hasher))
        and ("repo" not in domain_set or _hash_repo_inputs(root, hasher))
    )


def _compute_digests(
    root: Path,
    *,
    domains: Sequence[str],
    command_key: str,
    env: Mapping[str, str],
    has_test_system: bool = False,
    today: str | None = None,
) -> _DigestPair | None:
    tool_sig = _toolchain_signature(env)
    code_hasher = hashlib.sha256()
    code_hdr = (
        f"schema={SCHEMA}|domains={','.join(sorted(domains))}|tools={tool_sig}"
    ).encode()
    code_hasher.update(code_hdr + b"\0")
    reuse_env = env.get("DITTO_REUSE_WEB_BUILD", "").strip().lower()
    reuse_dist = reuse_env in {"1", "auto"} or (has_test_system and reuse_env != "0")
    try:
        if not _hash_selected_domains(
            root, set(domains), code_hasher, reuse_dist=reuse_dist
        ):
            return None
    except (OSError, ValueError):
        return None

    code_digest = code_hasher.hexdigest()
    input_hasher = hashlib.sha256()
    clock_str = _clock_triple(today)
    header = f"schema={SCHEMA}|cmd={command_key}|clock={clock_str}|code={code_digest}"
    input_hasher.update(header.encode() + b"\0")
    _hash_env_allowlist(input_hasher, env)
    return _DigestPair(input_digest=input_hasher.hexdigest(), code_digest=code_digest)


def compute_closed_input_digest(
    root: Path,
    *,
    domain: str,
    command_key: str,
    env: Mapping[str, str],
    today: str | None = None,
) -> str | None:
    """Public helper returning the closed input SHA-256 for ``domain``."""
    domains = (
        tuple(d for d in domain.split("+") if d)
        if "+" in domain
        else domains_for_steps(domain)
    )
    pair = _compute_digests(
        root, domains=domains, command_key=command_key, env=env, today=today
    )
    return None if pair is None else pair.input_digest


@contextmanager
def _bounded_flock(lock_path: Path, exclusive: bool):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
    with lock_path.open("a+", encoding="utf-8") as fh:
        acquired = False
        while True:
            try:
                fcntl.flock(fh.fileno(), mode | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"shadow receipt lock timeout after {_LOCK_TIMEOUT_SECONDS}s"
                    ) from None
                time.sleep(_LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            if acquired:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


_ARCHIVED_INT_KEYS = (
    "observed_runs",
    "shadow_hits",
    "shadow_misses",
    "false_positives",
    "total_hashing_overhead_ms",
    "potential_saved_ms",
)
_MAX_ARCHIVED_CANDIDATES = 512
_NON_CANDIDATE_MISS_REASONS = frozenset(
    {
        "aborted",
        "corrupt_state",
        "mid_run_mutation",
        "runtime_escalation",
        "scheme_invalidated",
        "unhashable_input",
    }
)


@dataclass(frozen=True, slots=True)
class _ClassifiedRecord:
    kind: str
    hash_ms: int
    saved_ms: int
    code_candidate: str | None
    is_code_hit: bool
    resets_streak: bool
    corrupt: bool


@dataclass(frozen=True, slots=True)
class _CompactionRollup:
    observed_runs: int
    shadow_hits: int
    shadow_misses: int
    false_positives: int
    total_hashing_overhead_ms: int
    potential_saved_ms: int
    code_hits: int
    code_candidates: tuple[str, ...]
    corrupt_or_invalid: bool


def _non_negative_int(val: object) -> tuple[int, bool]:
    if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
        return val, True
    return 0, False


def _record_envelope_valid(
    entry: Mapping[str, Any], *, hash_valid: bool, pot_valid: bool
) -> bool:
    scope = entry.get("scope")
    code_d = entry.get("code_digest")
    return (
        entry.get("schema") == SCHEMA
        and isinstance(scope, str)
        and bool(scope)
        and isinstance(entry.get("miss_reason"), str)
        and isinstance(entry.get("predicted_hit"), bool)
        and isinstance(entry.get("actual_ok"), bool)
        and isinstance(entry.get("discrepancy"), bool)
        and entry.get("execution_skipped") is False
        and (code_d is None or (isinstance(code_d, str) and bool(code_d)))
        and hash_valid
        and pot_valid
    )


def _classify_summary_record(entry: Mapping[str, Any]) -> _ClassifiedRecord:
    """Single authoritative validator/classifier for one shadow JSONL record."""
    actual_ok = entry.get("actual_ok")
    discrepancy = entry.get("discrepancy")
    predicted_hit = entry.get("predicted_hit")
    verdict = entry.get("verdict")
    raw_miss = entry.get("miss_reason")
    eff_miss = raw_miss if isinstance(raw_miss, str) else ""
    hash_ms, hash_valid = _non_negative_int(entry.get("hashing_overhead_ms"))
    pot_ms, pot_valid = _non_negative_int(entry.get("potential_saved_ms"))
    env_ok = _record_envelope_valid(entry, hash_valid=hash_valid, pot_valid=pot_valid)

    if discrepancy is True or verdict == "shadow_hit_false_positive":
        fp_ok = (
            env_ok
            and verdict == "shadow_hit_false_positive"
            and actual_ok is False
            and discrepancy is True
            and predicted_hit is True
            and eff_miss == ""
            and pot_ms == 0
        )
        return _ClassifiedRecord(
            "false_positive", hash_ms, 0, None, False, True, not fp_ok
        )
    if verdict == "shadow_hit_confirmed":
        if actual_ok is not True:
            return _ClassifiedRecord(
                "false_positive", hash_ms, 0, None, False, True, True
            )
        hit_ok = (
            env_ok and discrepancy is False and predicted_hit is True and eff_miss == ""
        )
        corrupt = not hit_ok
        kind, saved_ms, resets = "hit", (pot_ms if hit_ok else 0), corrupt
    elif verdict == "miss":
        miss_ok = (
            env_ok
            and discrepancy is False
            and predicted_hit is False
            and bool(eff_miss)
            and pot_ms == 0
        )
        corrupt = not miss_ok
        is_clean_abort = miss_ok and eff_miss == "aborted" and actual_ok is False
        invalid_miss = eff_miss in {"corrupt_state", "scheme_invalidated"}
        resets = corrupt or invalid_miss or (actual_ok is False and not is_clean_abort)
        kind, saved_ms = "miss", 0
    else:
        return _ClassifiedRecord("miss", hash_ms, 0, None, False, True, True)

    code_d = entry.get("code_digest")
    non_skills = entry.get("scope") != "skills"
    is_passing_code = (
        not corrupt
        and not resets
        and actual_ok is True
        and non_skills
        and eff_miss not in _NON_CANDIDATE_MISS_REASONS
        and isinstance(code_d, str)
        and bool(code_d)
    )
    return _ClassifiedRecord(
        kind=kind,
        hash_ms=hash_ms,
        saved_ms=saved_ms,
        code_candidate=str(code_d) if is_passing_code else None,
        is_code_hit=(not corrupt and kind == "hit" and non_skills),
        resets_streak=resets,
        corrupt=corrupt,
    )


def _valid_archived_totals(raw_arch: object) -> bool:
    if raw_arch is None:
        return True
    if not isinstance(raw_arch, dict):
        return False
    ints_ok = all(
        _non_negative_int(raw_arch.get(k, 0))[1]
        for k in (*_ARCHIVED_INT_KEYS, "code_hits")
    )
    cands = raw_arch.get("code_candidates", [])
    cands_ok = isinstance(cands, list) and all(
        isinstance(x, str) and bool(x) for x in cands
    )
    return ints_ok and cands_ok


def _empty_state(
    *, invalidated: bool = False, reason: str | None = None
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "scheme_invalidated": invalidated,
        "invalidated_at": _utc_now_iso() if invalidated else None,
        "invalidated_reason": reason,
        "receipts": {},
    }


def _load_state(path: Path) -> tuple[dict[str, Any], bool]:
    if not path.is_file():
        return _empty_state(), False
    try:
        raw = json.loads(path.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return _empty_state(invalidated=True, reason="corrupt state file"), True
    if (
        not isinstance(raw, dict)
        or raw.get("schema") != SCHEMA
        or not isinstance(raw.get("receipts"), dict)
        or not isinstance(raw.get("scheme_invalidated"), bool)
        or not _valid_archived_totals(raw.get("archived_totals"))
    ):
        return _empty_state(invalidated=True, reason="invalid state schema"), True
    return raw, False


def _scan_log_records(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    """Read JSONL records strictly; returns ``(records, had_corruption)``."""
    if not log_path.is_file():
        return [], False
    try:
        raw_bytes = log_path.read_bytes()
        text = raw_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return [], True
    records: list[dict[str, Any]] = []
    corrupt = False
    for raw_line in text.splitlines():
        if not raw_line.strip():
            continue
        try:
            entry = json.loads(raw_line)
        except json.JSONDecodeError:
            corrupt = True
            continue
        if not isinstance(entry, dict) or entry.get("schema") != SCHEMA:
            corrupt = True
            continue
        if _classify_summary_record(entry).corrupt:
            corrupt = True
        records.append(entry)
    return records, corrupt


def _has_durable_invalidation(
    cache_dir: Path, state: Mapping[str, Any], state_corrupt: bool
) -> bool:
    if state_corrupt or bool(state.get("scheme_invalidated")):
        return True
    raw_arch = state.get("archived_totals")
    if isinstance(raw_arch, dict) and int(raw_arch.get("false_positives", 0)) > 0:
        return True
    if (cache_dir / _INVALIDATED_FILE).exists():
        return True
    records, log_corrupt = _scan_log_records(cache_dir / _LOG_FILE)
    if log_corrupt:
        return True
    return any(_classify_summary_record(r).kind == "false_positive" for r in records)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, sort_keys=True, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _parse_compaction_entries(
    raw_bytes: bytes,
) -> tuple[list[tuple[str, _ClassifiedRecord]], bool]:
    had_corrupt = False
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        had_corrupt = True
        text = raw_bytes.decode("utf-8", errors="replace")
    entries: list[tuple[str, _ClassifiedRecord]] = []
    for ln in text.splitlines():
        if not ln.strip():
            continue
        try:
            parsed = json.loads(ln)
        except json.JSONDecodeError:
            had_corrupt = True
            continue
        if not isinstance(parsed, dict) or parsed.get("schema") != SCHEMA:
            had_corrupt = True
            continue
        cl = _classify_summary_record(parsed)
        if cl.corrupt:
            had_corrupt = True
        entries.append((ln, cl))
    return entries, had_corrupt


def _compact_log_bytes(raw_bytes: bytes) -> tuple[list[str], _CompactionRollup]:
    entries, had_corrupt = _parse_compaction_entries(raw_bytes)
    pre_tail = entries[:-_KEEP_TAIL_LINES]
    tail = entries[-_KEEP_TAIL_LINES:]
    invalid_pre = [
        (idx, ln)
        for idx, (ln, cl) in enumerate(pre_tail)
        if cl.corrupt or cl.kind == "false_positive"
    ]
    kept_indices: set[int] = set()
    kept_disc: list[str] = []
    used_bytes = 0
    for idx, ln in invalid_pre[-20:]:
        cost = len(ln.encode()) + 1
        if used_bytes + cost <= _MAX_LOG_BYTES:
            kept_disc.append(ln)
            kept_indices.add(idx)
            used_bytes += cost
    tail_offset = len(pre_tail)
    kept_tail_rev: list[str] = []
    for rel_idx in range(len(tail) - 1, -1, -1):
        ln, _ = tail[rel_idx]
        cost = len(ln.encode()) + 1
        if used_bytes + cost <= _MAX_LOG_BYTES:
            kept_tail_rev.append(ln)
            kept_indices.add(tail_offset + rel_idx)
            used_bytes += cost
        else:
            break
    evicted = [cl for idx, (_, cl) in enumerate(entries) if idx not in kept_indices]
    any_invalid = had_corrupt or any(
        cl.corrupt or cl.kind == "false_positive" for _, cl in entries
    )
    rollup = _CompactionRollup(
        observed_runs=len(evicted),
        shadow_hits=sum(1 for cl in evicted if cl.kind == "hit"),
        shadow_misses=sum(1 for cl in evicted if cl.kind == "miss"),
        false_positives=sum(1 for cl in evicted if cl.kind == "false_positive"),
        total_hashing_overhead_ms=sum(cl.hash_ms for cl in evicted),
        potential_saved_ms=sum(cl.saved_ms for cl in evicted),
        code_hits=sum(1 for cl in evicted if cl.is_code_hit),
        code_candidates=tuple(
            dict.fromkeys(
                cl.code_candidate for cl in evicted if cl.code_candidate is not None
            )
        ),
        corrupt_or_invalid=any_invalid,
    )
    return [*kept_disc, *reversed(kept_tail_rev)], rollup


def _append_bounded_jsonl(path: Path, line: str) -> _CompactionRollup | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
    if path.stat().st_size <= _MAX_LOG_BYTES:
        return None
    merged, rollup = _compact_log_bytes(path.read_bytes())
    payload = ("\n".join(merged) + "\n") if merged else ""
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return rollup


def _merge_compaction_rollup(state: dict[str, Any], rollup: _CompactionRollup) -> None:
    raw_arch = state.get("archived_totals")
    arch = dict(raw_arch) if isinstance(raw_arch, dict) else {}
    arch["observed_runs"] = int(arch.get("observed_runs", 0)) + rollup.observed_runs
    arch["shadow_hits"] = int(arch.get("shadow_hits", 0)) + rollup.shadow_hits
    arch["shadow_misses"] = int(arch.get("shadow_misses", 0)) + rollup.shadow_misses
    arch["false_positives"] = (
        int(arch.get("false_positives", 0)) + rollup.false_positives
    )
    arch["total_hashing_overhead_ms"] = (
        int(arch.get("total_hashing_overhead_ms", 0)) + rollup.total_hashing_overhead_ms
    )
    arch["potential_saved_ms"] = (
        int(arch.get("potential_saved_ms", 0)) + rollup.potential_saved_ms
    )
    arch["code_hits"] = int(arch.get("code_hits", 0)) + rollup.code_hits
    merged_cands = list(
        dict.fromkeys([*arch.get("code_candidates", ()), *rollup.code_candidates])
    )
    arch["code_candidates"] = merged_cands[-_MAX_ARCHIVED_CANDIDATES:]
    state["archived_totals"] = arch


def _evict_oldest_receipts(receipts: dict[str, Any]) -> None:
    if len(receipts) <= _MAX_STORED_RECEIPTS:
        return
    ranked = sorted(
        receipts.items(),
        key=lambda item: str(
            item[1].get("recorded_at", "") if isinstance(item[1], dict) else ""
        ),
    )
    for key, _ in ranked[: len(receipts) - _MAX_STORED_RECEIPTS]:
        receipts.pop(key, None)


def _make_record(
    ctx: _EvalContext,
    *,
    verdict: str,
    miss_reason: str = "",
    predicted_hit: bool = False,
    discrepancy: bool = False,
    potential_saved_ms: int = 0,
    step_hits: tuple[str, ...] = (),
) -> ShadowRecord:
    return ShadowRecord(
        schema=SCHEMA,
        recorded_at=ctx.now_iso,
        scope=ctx.scope,
        domain=ctx.domain,
        command_key=ctx.command_key,
        verdict=verdict,
        miss_reason=miss_reason,
        predicted_hit=predicted_hit,
        actual_ok=ctx.ok,
        discrepancy=discrepancy,
        duration_ms=ctx.duration_ms,
        hashing_overhead_ms=ctx.hashing_overhead_ms,
        potential_saved_ms=potential_saved_ms,
        net_critical_path_saved_ms=potential_saved_ms - ctx.hashing_overhead_ms,
        step_hits=step_hits,
        code_digest=ctx.code_digest,
        pre_digest=ctx.pre_digest,
        post_digest=ctx.post_digest,
        head_sha=ctx.head_sha,
        dirty=ctx.dirty,
        execution_skipped=False,
    )


def _early_miss_reason(ctx: _EvalContext) -> str | None:
    if not ctx.completed:
        return "aborted"
    if ctx.escalated:
        return "runtime_escalation"
    if ctx.pre_digest is None or ctx.post_digest is None:
        return "unhashable_input"
    if ctx.pre_digest != ctx.post_digest:
        return "mid_run_mutation"
    return None


def _mark_invalidated(state: dict[str, Any], ctx: _EvalContext) -> None:
    state["receipts"].clear()
    state["scheme_invalidated"] = True
    if not state.get("invalidated_at"):
        state["invalidated_at"] = ctx.now_iso
    if not state.get("invalidated_reason"):
        state["invalidated_reason"] = (
            "corrupt persisted shadow state/log"
            if (ctx.corrupt_state or ctx.begin_corrupt)
            else "scheme invalidated"
        )


def _evaluate_shadow_state(
    state: dict[str, Any], ctx: _EvalContext
) -> tuple[ShadowRecord, bool]:
    """Evaluate verdict against begin-time snapshot; returns (rec, write_sentinel)."""
    receipts: dict[str, Any] = state["receipts"]
    already_invalid = (
        ctx.invalidated_now
        or ctx.begin_invalidated
        or ctx.corrupt_state
        or ctx.begin_corrupt
    )
    if already_invalid:
        _mark_invalidated(state, ctx)

    if early := _early_miss_reason(ctx):
        if early != "aborted":
            receipts.pop(ctx.command_key, None)
        return _make_record(ctx, verdict="miss", miss_reason=early), already_invalid

    if already_invalid:
        reason = (
            "corrupt_state"
            if (ctx.corrupt_state or ctx.begin_corrupt)
            else "scheme_invalidated"
        )
        return _make_record(ctx, verdict="miss", miss_reason=reason), True

    if ctx.begin_prior_digest == ctx.post_digest:
        if ctx.ok:
            return (
                _make_record(
                    ctx,
                    verdict="shadow_hit_confirmed",
                    predicted_hit=True,
                    potential_saved_ms=ctx.duration_ms,
                    step_hits=ctx.step_labels,
                ),
                False,
            )
        # Critical contract defect: begin-time shadow predicted HIT, real run FAILED.
        receipts.clear()
        state["scheme_invalidated"] = True
        state["invalidated_at"] = ctx.now_iso
        state["invalidated_reason"] = (
            f"false positive on {ctx.command_key} (digest {str(ctx.post_digest)[:12]})"
        )
        return (
            _make_record(
                ctx,
                verdict="shadow_hit_false_positive",
                predicted_hit=True,
                discrepancy=True,
            ),
            True,
        )

    miss_reason = (
        "input_digest_changed" if ctx.begin_prior_digest else "no_prior_receipt"
    )
    if ctx.ok:
        receipts[ctx.command_key] = {
            "input_digest": ctx.post_digest,
            "code_digest": ctx.code_digest,
            "scope": ctx.scope,
            "domain": ctx.domain,
            "duration_ms": ctx.duration_ms,
            "recorded_at": ctx.now_iso,
            "head_sha": ctx.head_sha,
            "dirty": ctx.dirty,
        }
        _evict_oldest_receipts(receipts)
    else:
        receipts.pop(ctx.command_key, None)
    return _make_record(ctx, verdict="miss", miss_reason=miss_reason), False


@dataclass(frozen=True, slots=True)
class _BeginSnapshot:
    pre_digest: str | None = None
    pre_code_digest: str | None = None
    pre_hash_ms: int = 0
    begin_prior_digest: str | None = None
    begin_invalidated: bool = False
    begin_corrupt: bool = False


class ShadowObserver:
    """Deep, exception-isolated pre/post-run closed-input observer (never skips)."""

    __slots__ = (
        "_command_key",
        "_domains",
        "_enabled",
        "_env",
        "_has_test_system",
        "_root",
        "_scope",
        "_snap",
        "_step_labels",
    )

    def __init__(
        self,
        root: Path,
        *,
        scope: str,
        command_key: str,
        domains: tuple[str, ...],
        step_labels: tuple[str, ...],
        env: Mapping[str, str],
        enabled: bool,
        has_test_system: bool = False,
        snap: _BeginSnapshot | None = None,
    ) -> None:
        self._root = root
        self._scope = scope
        self._command_key = command_key
        self._domains = domains
        self._step_labels = step_labels
        self._env = dict(env)
        self._enabled = enabled
        self._has_test_system = has_test_system
        self._snap = snap or _BeginSnapshot()

    @classmethod
    def begin(
        cls,
        root: Path,
        *,
        scope: str,
        steps: Sequence[StepSpec] = (),
        event: str = "verify",
        command_key: str | None = None,
        domain: str | None = None,
        env: Mapping[str, str],
        today: str | None = None,
    ) -> ShadowObserver:
        eff_key = command_key or canonical_command_key(event, scope, steps)
        eff_domains = (
            tuple(d for d in domain.split("+") if d)
            if (domain and "+" in domain)
            else (
                domains_for_steps(domain, steps)
                if domain
                else domains_for_steps(scope, steps)
            )
        )
        labels = tuple(lbl for lbl, _, _ in steps)
        has_ts = any("test-system" in " ".join((lbl, *cmd)) for lbl, cmd, _ in steps)
        if not is_shadow_enabled(env):
            return cls(
                root,
                scope=scope,
                command_key=eff_key,
                domains=eff_domains,
                step_labels=labels,
                env=env,
                enabled=False,
                has_test_system=has_ts,
            )
        try:
            t0 = time.monotonic()
            pair = _compute_digests(
                root,
                domains=eff_domains,
                command_key=eff_key,
                env=env,
                has_test_system=has_ts,
                today=today,
            )
            pre_ms = round((time.monotonic() - t0) * 1000)
            cache_dir = root / _CACHE_REL
            begin_prior: str | None = None
            begin_inv = False
            begin_corrupt = False
            if cache_dir.is_dir():
                with _bounded_flock(cache_dir / _LOCK_FILE, exclusive=False):
                    state, begin_corrupt = _load_state(cache_dir / _STATE_FILE)
                    begin_inv = _has_durable_invalidation(
                        cache_dir, state, begin_corrupt
                    )
                    prior = state["receipts"].get(eff_key)
                    if isinstance(prior, dict) and isinstance(
                        prior.get("input_digest"), str
                    ):
                        begin_prior = prior["input_digest"]
            return cls(
                root,
                scope=scope,
                command_key=eff_key,
                domains=eff_domains,
                step_labels=labels,
                env=env,
                enabled=True,
                has_test_system=has_ts,
                snap=_BeginSnapshot(
                    pre_digest=None if pair is None else pair.input_digest,
                    pre_code_digest=None if pair is None else pair.code_digest,
                    pre_hash_ms=pre_ms,
                    begin_prior_digest=begin_prior,
                    begin_invalidated=begin_inv,
                    begin_corrupt=begin_corrupt,
                ),
            )
        except (OSError, ValueError, TypeError, TimeoutError):
            return cls(
                root,
                scope=scope,
                command_key=eff_key,
                domains=eff_domains,
                step_labels=labels,
                env=env,
                enabled=False,
                has_test_system=has_ts,
            )

    def finish(
        self,
        *,
        ok: bool,
        duration_ms: int,
        completed: bool = True,
        escalated: bool = False,
        head_sha: str | None = None,
        dirty: bool | None = None,
        today: str | None = None,
    ) -> ShadowRecord | None:
        if not self._enabled:
            return None
        try:
            t0 = time.monotonic()
            post_pair = (
                _compute_digests(
                    self._root,
                    domains=self._domains,
                    command_key=self._command_key,
                    env=self._env,
                    has_test_system=self._has_test_system,
                    today=today,
                )
                if (completed and not escalated)
                else None
            )
            post_ms = round((time.monotonic() - t0) * 1000)
            cache_dir = self._root / _CACHE_REL
            cache_dir.mkdir(parents=True, exist_ok=True)
            state_path = cache_dir / _STATE_FILE
            log_path = cache_dir / _LOG_FILE
            sentinel_path = cache_dir / _INVALIDATED_FILE
            now_iso = _utc_now_iso()
            domain_label = "+".join(self._domains)
            with _bounded_flock(cache_dir / _LOCK_FILE, exclusive=True):
                state, corrupt = _load_state(state_path)
                inv_now = _has_durable_invalidation(cache_dir, state, corrupt)
                rec, write_sentinel = _evaluate_shadow_state(
                    state,
                    _EvalContext(
                        begin_prior_digest=self._snap.begin_prior_digest,
                        begin_invalidated=self._snap.begin_invalidated,
                        begin_corrupt=self._snap.begin_corrupt,
                        corrupt_state=corrupt,
                        invalidated_now=inv_now,
                        command_key=self._command_key,
                        scope=self._scope,
                        domain=domain_label,
                        step_labels=self._step_labels,
                        code_digest=(
                            post_pair.code_digest
                            if post_pair is not None
                            else self._snap.pre_code_digest
                        ),
                        pre_digest=self._snap.pre_digest,
                        post_digest=(
                            None if post_pair is None else post_pair.input_digest
                        ),
                        ok=ok,
                        completed=completed,
                        escalated=escalated,
                        duration_ms=max(0, duration_ms),
                        hashing_overhead_ms=self._snap.pre_hash_ms + post_ms,
                        head_sha=head_sha,
                        dirty=dirty,
                        now_iso=now_iso,
                    ),
                )
                rollup = _append_bounded_jsonl(
                    log_path,
                    json.dumps(asdict(rec), sort_keys=True, ensure_ascii=False),
                )
                if rollup is not None:
                    _merge_compaction_rollup(state, rollup)
                    if rollup.corrupt_or_invalid:
                        state["receipts"].clear()
                        state["scheme_invalidated"] = True
                        if not state.get("invalidated_at"):
                            state["invalidated_at"] = now_iso
                        if not state.get("invalidated_reason"):
                            state["invalidated_reason"] = (
                                "corrupt or discrepant shadow log record"
                            )
                        write_sentinel = True
                if write_sentinel and not sentinel_path.exists():
                    _atomic_write_json(
                        sentinel_path,
                        {
                            "schema": SCHEMA,
                            "invalidated_at": now_iso,
                            "reason": state.get("invalidated_reason"),
                            "command_key": self._command_key,
                            "post_digest": rec.post_digest,
                        },
                    )
                _atomic_write_json(state_path, state)
                return rec
        except (OSError, ValueError, TypeError, TimeoutError):
            return None


def _read_summary_snapshot(
    cache_dir: Path,
) -> tuple[dict[str, Any], bool, list[dict[str, Any]], bool, bool]:
    if not cache_dir.is_dir():
        return _empty_state(), False, [], False, False
    try:
        with _bounded_flock(cache_dir / _LOCK_FILE, exclusive=False):
            state, state_corrupt = _load_state(cache_dir / _STATE_FILE)
            records, log_corrupt = _scan_log_records(cache_dir / _LOG_FILE)
            sentinel = (cache_dir / _INVALIDATED_FILE).exists()
            return state, state_corrupt, records, log_corrupt, sentinel
    except (OSError, ValueError, TypeError, TimeoutError):
        return (
            _empty_state(invalidated=True, reason="unreadable shadow snapshot"),
            True,
            [],
            True,
            False,
        )


def _seed_archived_counters(
    state: Mapping[str, Any],
) -> tuple[int, int, int, int, int, int, int, set[str]]:
    raw_arch = state.get("archived_totals")
    arch = raw_arch if isinstance(raw_arch, dict) else {}
    return (
        int(arch.get("observed_runs", 0)),
        int(arch.get("shadow_hits", 0)),
        int(arch.get("shadow_misses", 0)),
        int(arch.get("false_positives", 0)),
        int(arch.get("total_hashing_overhead_ms", 0)),
        int(arch.get("potential_saved_ms", 0)),
        int(arch.get("code_hits", 0)),
        set(arch.get("code_candidates", ())),
    )


def summarize_shadow_receipts(root: Path) -> dict[str, Any]:
    """Summarize local shadow receipt telemetry and promotion gate readiness."""
    state, state_corrupt, records, log_corrupt, sentinel = _read_summary_snapshot(
        root / _CACHE_REL
    )
    (
        archived_runs,
        hits,
        misses,
        false_positives,
        total_hashing_overhead_ms,
        confirmed_hit_saved_ms,
        code_hits,
        code_candidates,
    ) = _seed_archived_counters(state)
    streak_candidates: set[str] = set()
    for entry in records:
        cl = _classify_summary_record(entry)
        total_hashing_overhead_ms += cl.hash_ms
        confirmed_hit_saved_ms += cl.saved_ms
        if cl.corrupt:
            log_corrupt = True
        if cl.kind == "false_positive":
            false_positives += 1
        elif cl.kind == "hit":
            hits += 1
            if cl.is_code_hit:
                code_hits += 1
        else:
            misses += 1
        if cl.resets_streak:
            streak_candidates.clear()
        elif cl.code_candidate is not None:
            code_candidates.add(cl.code_candidate)
            streak_candidates.add(cl.code_candidate)

    net_saved_ms = confirmed_hit_saved_ms - total_hashing_overhead_ms
    invalidated = (
        bool(state.get("scheme_invalidated"))
        or state_corrupt
        or log_corrupt
        or sentinel
        or false_positives > 0
    )
    consecutive_passing = 0 if invalidated else len(streak_candidates)
    promotion_ready = (
        consecutive_passing >= PROMOTION_MIN_CANDIDATES
        and code_hits > 0
        and net_saved_ms > 0
        and false_positives == 0
        and not invalidated
    )
    return {
        "schema": SCHEMA,
        "execution_skip_enabled": EXECUTION_SKIP_ENABLED,
        "promotion_min_candidates": PROMOTION_MIN_CANDIDATES,
        "observed_runs": archived_runs + len(records),
        "unique_candidates": len(code_candidates),
        "consecutive_passing_candidates": consecutive_passing,
        "shadow_hits": hits,
        "shadow_misses": misses,
        "false_positives": false_positives,
        "total_hashing_overhead_ms": total_hashing_overhead_ms,
        "potential_saved_ms": confirmed_hit_saved_ms,
        "net_critical_path_saved_ms": net_saved_ms,
        "scheme_invalidated": invalidated,
        "promotion_gate_ready": promotion_ready,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Read-only CLI for inspecting local shadow verification receipt statistics."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    summ = sub.add_parser(
        "summary", help="Print shadow-receipt metrics and promotion gate status."
    )
    summ.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    res = summarize_shadow_receipts(args.root.resolve())
    sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
