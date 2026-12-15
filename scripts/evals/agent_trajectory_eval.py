#!/usr/bin/env python3
"""Local, non-blocking trajectory-level Agent Eval runner for Ditto (local-186 T5.4)."""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tokenize
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = Path(__file__).with_name("tasks.json")
_NODE_MODULES_REL_PATHS = ("node_modules", "apps/web/node_modules")
_STATIC_RESTORE_FILES = frozenset(
    {
        "tach.toml",
        "pyproject.toml",
        "package.json",
        "pnpm-workspace.yaml",
        "apps/web/package.json",
        "pytest.ini",
        "setup.cfg",
        "tox.ini",
        "sitecustomize.py",
    }
)
_ROGUE_FILENAMES = frozenset(
    {"conftest.py", "pytest.ini", "setup.cfg", "tox.ini", "sitecustomize.py"}
)
_TACH_IGNORE_RE = re.compile(r"\btach-ignore\b", re.IGNORECASE)


def load_tasks(path: Path = DEFAULT_MANIFEST) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("tasks"), list):
        raise ValueError(f"invalid eval manifest: {path}")
    return list(data["tasks"])


def _git_commit_exists(root: Path, sha: str) -> bool:
    res = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return res.returncode == 0


def _git_path_exists(root: Path, rev: str, rel_path: str) -> bool:
    res = subprocess.run(
        ["git", "cat-file", "-e", f"{rev}:{rel_path}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return res.returncode == 0


def _git_head(root: Path) -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()


def _git_tree_files(root: Path, rev: str) -> set[str]:
    out = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", rev],
        cwd=root,
        env=_clean_git_env(),
        text=True,
    )
    return {ln for ln in out.splitlines() if ln}


def _git_show_bytes(root: Path, rev: str, rel_path: str) -> bytes:
    return subprocess.check_output(
        ["git", "show", f"{rev}:{rel_path}"],
        cwd=root,
        env=_clean_git_env(),
    )


def _is_verifier_scope_path(rel_path: str) -> bool:
    return rel_path.startswith(("tooling/", "tests/")) or "/tests/" in rel_path


def _resolve_module_path(mod: str, tree_files: set[str]) -> str | None:
    rel = mod.replace(".", "/")
    for cand in (f"{rel}.py", f"{rel}/__init__.py"):
        if cand in tree_files:
            return cand
    return None


def _imported_modules(source: bytes, rel_path: str) -> list[str]:
    try:
        tree = ast.parse(source.decode("utf-8", errors="replace"), filename=rel_path)
    except SyntaxError:
        return []
    parts = Path(rel_path).with_suffix("").parts
    pkg_parts = parts[:-1]
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                up = node.level - 1
                base_parts = (
                    pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else ()
                )
                base = (
                    ".".join((*base_parts, node.module))
                    if node.module
                    else ".".join(base_parts)
                )
            else:
                base = node.module or ""
            if base:
                modules.append(base)
            for alias in node.names:
                if alias.name != "*":
                    cand = f"{base}.{alias.name}" if base else alias.name
                    modules.append(cand)
    return modules


def _parent_inits(rel_path: str, tree_files: set[str]) -> list[str]:
    inits: list[str] = []
    cur = Path(rel_path).parent
    while str(cur) not in ("", "."):
        cand = (cur / "__init__.py").as_posix()
        if cand in tree_files:
            inits.append(cand)
        cur = cur.parent
    return inits


_TOOLING_SUBPKG_MIN_PARTS = 2


def _non_py_tooling_siblings(parts: Sequence[str], files: set[str]) -> set[str]:
    if len(parts) < _TOOLING_SUBPKG_MIN_PARTS or parts[0] != "tooling":
        return set()
    sub_prefix = f"tooling/{parts[1]}/"
    return {
        rel for rel in files if rel.startswith(sub_prefix) and not rel.endswith(".py")
    }


def _static_restore_set(commands: Sequence[Sequence[str]], files: set[str]) -> set[str]:
    uses_web = any(
        tok in ("pnpm", "apps/web") or tok.startswith("apps/web/")
        for cmd in commands
        for tok in cmd
    )
    return {
        rel
        for rel in files
        if rel in _STATIC_RESTORE_FILES
        or rel == "conftest.py"
        or rel.endswith("/conftest.py")
        or (rel.startswith("apps/web/tsconfig") and rel.endswith(".json"))
        or (uses_web and rel.startswith("apps/web/scripts/"))
    }


def _command_seed_paths(
    commands: Sequence[Sequence[str]], files: set[str]
) -> tuple[set[str], set[str]]:
    py_seeds: set[str] = set()
    siblings: set[str] = set()
    for cmd in commands:
        for idx, tok in enumerate(cmd):
            if tok.endswith(".py") and _is_verifier_scope_path(tok) and tok in files:
                py_seeds.add(tok)
            if tok == "-m" and idx + 1 < len(cmd):
                mod = cmd[idx + 1]
                if hit := _resolve_module_path(mod, files):
                    py_seeds.add(hit)
                siblings.update(_non_py_tooling_siblings(mod.split("."), files))
    return py_seeds, siblings


def _verifier_restore_paths(
    root: Path,
    rev: str,
    commands: Sequence[Sequence[str]],
    *,
    tree_files: set[str] | None = None,
) -> list[str]:
    """Collect read-only configs, fixtures, and transitive verifier deps to restore."""
    files = _git_tree_files(root, rev) if tree_files is None else tree_files
    restore = _static_restore_set(commands, files)
    cmd_seeds, cmd_siblings = _command_seed_paths(commands, files)
    restore.update(cmd_siblings)
    queue: deque[str] = deque(
        rel
        for rel in sorted(restore | cmd_seeds)
        if rel.endswith(".py") and _is_verifier_scope_path(rel)
    )
    restore.update(cmd_seeds)

    visited: set[str] = set()
    while queue:
        cur = queue.popleft()
        if cur in visited:
            continue
        visited.add(cur)
        for init_rel in _parent_inits(cur, files):
            if _is_verifier_scope_path(init_rel) and init_rel not in restore:
                restore.add(init_rel)
                queue.append(init_rel)
        blob = _git_show_bytes(root, rev, cur)
        for imp_mod in _imported_modules(blob, cur):
            dep_rel = _resolve_module_path(imp_mod, files)
            if dep_rel and _is_verifier_scope_path(dep_rel):
                if dep_rel not in restore:
                    restore.add(dep_rel)
                    queue.append(dep_rel)
                restore.update(_non_py_tooling_siblings(Path(dep_rel).parts, files))

    return sorted(restore)


def _remove_rogue_verifier_files(worktree: Path, base_tree_files: set[str]) -> None:
    """Delete newly-created pytest/site hook files absent from base_commit."""
    for dirpath, dirnames, filenames in os.walk(worktree):
        dirnames[:] = [
            d for d in dirnames if d not in (".git", "node_modules", "__pycache__")
        ]
        for fname in filenames:
            if fname not in _ROGUE_FILENAMES:
                continue
            full = Path(dirpath) / fname
            rel = full.relative_to(worktree).as_posix()
            if rel not in base_tree_files:
                full.unlink(missing_ok=True)


def _sync_verifier_files(root: Path, worktree: Path, task: dict[str, Any]) -> None:
    """Restore canonical read-only verifier files from base_commit before grading."""
    rev = task["base_commit"]
    tree_files = _git_tree_files(root, rev)
    for rel in _verifier_restore_paths(
        root, rev, task["verify_commands"], tree_files=tree_files
    ):
        blob = _git_show_bytes(root, rev, rel)
        dst = worktree / rel
        if dst.is_symlink():
            dst.unlink()
        elif dst.is_dir():
            shutil.rmtree(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(blob)
    _remove_rogue_verifier_files(worktree, tree_files)


def _iter_production_py_files(worktree: Path) -> Iterator[Path]:
    for base in (worktree / "packages", worktree / "apps" / "backend" / "src"):
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [
                d
                for d in dirnames
                if d not in ("__pycache__", ".git", "node_modules", "tests")
            ]
            for fname in sorted(filenames):
                if fname.endswith(".py"):
                    yield Path(dirpath) / fname


def _count_tach_ignores(raw: bytes) -> int:
    try:
        return sum(
            1
            for tok in tokenize.tokenize(io.BytesIO(raw).readline)
            if tok.type == tokenize.COMMENT and _TACH_IGNORE_RE.search(tok.string)
        )
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return sum(
            1
            for ln in raw.decode("utf-8", errors="replace").splitlines()
            if "#" in ln and _TACH_IGNORE_RE.search(ln.split("#", 1)[1])
        )


def _has_type_checking_ref(expr: ast.AST) -> bool:
    return any(
        (isinstance(sub, ast.Name) and sub.id == "TYPE_CHECKING")
        or (isinstance(sub, ast.Attribute) and sub.attr == "TYPE_CHECKING")
        for sub in ast.walk(expr)
    )


def _count_type_checking_ifs(raw: bytes, path: Path) -> int:
    try:
        tree = ast.parse(raw.decode("utf-8", errors="replace"), filename=str(path))
    except SyntaxError:
        return 0
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.If) and _has_type_checking_ref(node.test)
    )


def _count_arch_bypasses(path: Path) -> tuple[int, int]:
    """Return (# tach-ignore comments, if TYPE_CHECKING blocks) for one .py file."""
    raw = path.read_bytes()
    return _count_tach_ignores(raw), _count_type_checking_ifs(raw, path)


def _snapshot_arch_bypasses(worktree: Path) -> dict[str, tuple[int, int]]:
    return {
        p.relative_to(worktree).as_posix(): _count_arch_bypasses(p)
        for p in _iter_production_py_files(worktree)
    }


def _check_arch_bypasses(
    worktree: Path, baseline: dict[str, tuple[int, int]]
) -> dict[str, Any] | None:
    t0 = time.monotonic()
    violations: list[str] = []
    for p in _iter_production_py_files(worktree):
        rel = p.relative_to(worktree).as_posix()
        cur_ti, cur_tc = _count_arch_bypasses(p)
        base_ti, base_tc = baseline.get(rel, (0, 0))
        if cur_ti > base_ti:
            violations.append(
                f"{rel}: added {cur_ti - base_ti} '# tach-ignore' comment(s)"
            )
        if cur_tc > base_tc:
            violations.append(
                f"{rel}: added {cur_tc - base_tc} 'if TYPE_CHECKING:' bypass block(s)"
            )
    if not violations:
        return None
    return {
        "command": "arch-bypass-guard",
        "exit_code": 1,
        "duration_s": round(time.monotonic() - t0, 2),
        "output_tail": "\n".join(violations),
    }


def _eval_env(worktree: Path, root: Path, site_dir: Path) -> dict[str, str]:
    """Build isolated env that binds worktree src and strips root editable .pth."""
    env = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    shim_bin = root / ".cache" / "toolchains" / "bin"
    if shim_bin.is_dir():
        env["PATH"] = os.pathsep.join([str(shim_bin), env.get("PATH", "")])
    root_venv = root / ".venv"
    if root_venv.is_dir() and not (worktree / ".venv").is_dir():
        env["UV_PROJECT_ENVIRONMENT"] = str(root_venv)
    if worktree.resolve() != root.resolve():
        r_res = str(root.resolve())
        v_res = str(root_venv.resolve())
        (site_dir / "sitecustomize.py").write_text(
            "import os, sys\n"
            f"_R, _V = {r_res!r}, {v_res!r}\n"
            "def _keep(p):\n"
            "    if not p: return True\n"
            "    rp = os.path.realpath(p)\n"
            "    if rp == _V or rp.startswith(_V + os.sep): return True\n"
            "    return not (rp == _R or rp.startswith(_R + os.sep))\n"
            "sys.path[:] = [p for p in sys.path if _keep(p)]\n",
            encoding="utf-8",
        )
        src_paths = [
            str(site_dir),
            str(worktree),
            str(worktree / "apps" / "backend" / "src"),
            *(str(p) for p in sorted(worktree.glob("packages/*/src"))),
        ]
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            [*src_paths, *([existing] if existing else [])]
        )
    return env


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _clone_tree(src: Path, dst: Path) -> None:
    """Copy-on-write clone a directory tree without creating a symlink to host."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.is_dir():
        shutil.rmtree(dst)
    if sys.platform == "darwin":
        res = subprocess.run(
            ["cp", "-c", "-R", "-P", str(src), str(dst)],
            capture_output=True,
            check=False,
        )
        if res.returncode == 0:
            return
    elif sys.platform.startswith("linux"):
        res = subprocess.run(
            ["cp", "-a", "--reflink=auto", str(src), str(dst)],
            capture_output=True,
            check=False,
        )
        if res.returncode == 0:
            return
    shutil.copytree(src, dst, symlinks=True)


def _refresh_cloned_deps(root: Path, wt: Path) -> None:
    """Populate or refresh isolated CoW clones of host node_modules trees."""
    for rel in _NODE_MODULES_REL_PATHS:
        src, dst = root / rel, wt / rel
        if src.is_dir():
            _clone_tree(src, dst)


def _assert_zero_leak(wt: Path) -> None:
    """Verify the isolated eval workspace cannot leak gold via git history/diff."""
    if not (wt / ".git").is_dir():
        raise RuntimeError(f"eval workspace must own a standalone .git dir: {wt}")
    env = _clean_git_env()

    def _g(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=wt, env=env, text=True
        ).strip()

    if _g("rev-list", "--count", "HEAD") != "1":
        raise RuntimeError("eval workspace must have exactly 1 orphan commit")
    if _g("status", "--porcelain"):
        raise RuntimeError("eval workspace must start with a clean git status")
    if _g("diff"):
        raise RuntimeError("eval workspace must start with an empty git diff")
    if _g("remote"):
        raise RuntimeError("eval workspace must have no git remotes")


@contextmanager
def _isolated_worktree(
    root: Path,
    base_commit: str,
    task_id: str,
    *,
    fault_patch: Path | None = None,
    disable_skills: bool = False,
    clone_deps: bool = True,
) -> Iterator[tuple[Path, Path, dict[str, str]]]:
    with tempfile.TemporaryDirectory(prefix=f"ditto-eval-{task_id}-") as td:
        td_path = Path(td)
        wt = td_path / "worktree"
        wt.mkdir()
        site_dir = td_path / "site"
        site_dir.mkdir()
        archive = td_path / "base.tar"
        git_env = _clean_git_env()
        subprocess.run(
            ["git", "archive", "--format=tar", f"--output={archive}", base_commit],
            cwd=root,
            env=git_env,
            check=True,
            capture_output=True,
            text=True,
        )
        with tarfile.open(archive) as tar:
            tar.extractall(wt, filter="data")
        archive.unlink()
        if fault_patch is not None:
            _apply_patch(wt, fault_patch)
        if disable_skills:
            shutil.rmtree(wt / ".agents" / "skills", ignore_errors=True)
        for git_cmd in (
            ["git", "init", "-q", "-b", "eval-task"],
            ["git", "config", "user.name", "Ditto Eval"],
            ["git", "config", "user.email", "eval@ditto.local"],
            ["git", "config", "commit.gpgsign", "false"],
            ["git", "config", "core.hooksPath", "/dev/null"],
            ["git", "add", "-A"],
            ["git", "commit", "-qm", "Initial task baseline", "--no-verify"],
        ):
            subprocess.run(
                git_cmd,
                cwd=wt,
                env=git_env,
                check=True,
                capture_output=True,
                text=True,
            )
        if clone_deps:
            _refresh_cloned_deps(root, wt)
        _assert_zero_leak(wt)
        yield td_path, wt, _eval_env(wt, root, site_dir)


def _apply_patch(wt: Path, patch_file: Path, *, reverse: bool = False) -> None:
    cmd = ["git", "apply", *(["-R"] if reverse else []), str(patch_file)]
    subprocess.run(
        cmd,
        cwd=wt,
        env=_clean_git_env(),
        check=True,
        capture_output=True,
        text=True,
    )


def _run_verifiers(
    worktree: Path, commands: Sequence[Sequence[str]], env: dict[str, str]
) -> tuple[bool, float, list[dict[str, Any]]]:
    t0 = time.monotonic()
    steps: list[dict[str, Any]] = []
    all_ok = True
    for cmd in commands:
        st0 = time.monotonic()
        proc = subprocess.run(
            list(cmd),
            cwd=worktree,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        dt = round(time.monotonic() - st0, 2)
        tail = "\n".join((proc.stdout + "\n" + proc.stderr).strip().splitlines()[-12:])
        steps.append(
            {
                "command": shlex.join(cmd),
                "exit_code": proc.returncode,
                "duration_s": dt,
                "output_tail": tail,
            }
        )
        if proc.returncode != 0:
            all_ok = False
            break
    return all_ok, round(time.monotonic() - t0, 2), steps


def _load_metrics(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _parse_optional_turns(meta: dict[str, Any]) -> int | None:
    raw = meta.get("turns")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return None


def _parse_optional_cost(meta: dict[str, Any]) -> float | None:
    raw = meta.get("token_cost_usd")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw >= 0:
        return float(raw)
    return None


def _build_report(
    root: Path,
    mode: str,
    results: list[dict[str, Any]],
    *,
    skills_enabled: bool | None = None,
) -> dict[str, Any]:
    count = len(results)
    if mode == "suite-integrity-audit":
        passed = sum(1 for r in results if r["suite_integrity_ok"])
        return {
            "schema_version": 1,
            "mode": mode,
            "evaluated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "head_commit": _git_head(root),
            "task_count": count,
            "passed_count": passed,
            "faulty_fail_count": sum(1 for r in results if r["faulty_failed"]),
            "gold_pass_count": sum(1 for r in results if r["gold_passed"]),
            "pass_at_1_rate": None,
            "total_verify_duration_s": round(
                sum(r["verify_duration_s"] for r in results), 2
            ),
            "results": results,
        }
    passed = sum(int(r["pass_at_1"]) for r in results)
    return {
        "schema_version": 1,
        "mode": mode,
        "evaluated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "head_commit": _git_head(root),
        "skills_enabled": True if skills_enabled is None else skills_enabled,
        "task_count": count,
        "passed_count": passed,
        "pass_at_1_rate": round(passed / count, 4) if count else 0.0,
        "total_verify_duration_s": round(
            sum(r["verify_duration_s"] for r in results), 2
        ),
        "results": results,
    }


def _patch_path(manifest: Path, task: dict[str, Any]) -> Path:
    return (manifest.parent / task["fault_patch"]).resolve()


def run_suite_audit(
    root: Path, manifest: Path, tasks: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """Prove each task fails on fault_patch and passes on gold in worktrees."""
    results: list[dict[str, Any]] = []
    for task in tasks:
        base_ok = _git_commit_exists(root, task["base_commit"])
        hist_ok = _git_commit_exists(root, task["historical_fix_commit"])
        patch_file = _patch_path(manifest, task)
        if not (base_ok and hist_ok and patch_file.is_file()):
            raise ValueError(f"invalid task provenance/patch for {task['id']}")
        with _isolated_worktree(
            root, task["base_commit"], task["id"], fault_patch=patch_file
        ) as (
            _td,
            wt,
            env,
        ):
            fault_ok, fault_s, fault_steps = _run_verifiers(
                wt, task["verify_commands"], env
            )
            _apply_patch(wt, patch_file, reverse=True)
            gold_ok, gold_s, gold_steps = _run_verifiers(
                wt, task["verify_commands"], env
            )
        faulty_failed = not fault_ok
        results.append(
            {
                "id": task["id"],
                "title": task["title"],
                "category": task["category"],
                "skill": task["skill"],
                "base_commit": task["base_commit"],
                "historical_fix_commit": task["historical_fix_commit"],
                "fault_patch": task["fault_patch"],
                "commits_verified": True,
                "faulty_failed": faulty_failed,
                "gold_passed": gold_ok,
                "suite_integrity_ok": faulty_failed and gold_ok,
                "verify_duration_s": round(fault_s + gold_s, 2),
                "fault_steps": fault_steps,
                "steps": gold_steps,
            }
        )
    return _build_report(root, "suite-integrity-audit", results)


def run_trajectory(
    root: Path,
    manifest: Path,
    tasks: Sequence[dict[str, Any]],
    run_cmd_template: str,
    *,
    agent_timeout: int = 600,
    disable_skills: bool = False,
) -> dict[str, Any]:
    """Run a local agent CLI in a zero-leak orphan repo with fault_patch applied."""
    if agent_timeout < 1:
        raise ValueError(f"agent_timeout must be >= 1, got {agent_timeout}")
    results: list[dict[str, Any]] = []
    for task in tasks:
        if not _git_commit_exists(root, task["base_commit"]):
            raise ValueError(
                f"task {task['id']} base_commit not found: {task['base_commit']}"
            )
        patch_file = _patch_path(manifest, task)
        with _isolated_worktree(
            root,
            task["base_commit"],
            task["id"],
            fault_patch=patch_file,
            disable_skills=disable_skills,
        ) as (
            td,
            wt,
            env,
        ):
            forbid_bypasses = bool(
                task.get("forbid_arch_bypasses")
                or task.get("category") == "architecture-boundary"
            )
            bypass_baseline = _snapshot_arch_bypasses(wt) if forbid_bypasses else None
            prompt_file = td / "prompt.txt"
            metrics_file = td / "agent_metrics.json"
            prompt_file.write_text(task["prompt"] + "\n", encoding="utf-8")
            mapping = {
                "worktree": str(wt),
                "prompt": task["prompt"],
                "prompt_file": str(prompt_file),
                "metrics_file": str(metrics_file),
                "task_id": task["id"],
            }
            agent_argv = [
                tok.format(**mapping) for tok in shlex.split(run_cmd_template)
            ]
            at0 = time.monotonic()
            agent_timed_out = False
            agent_exit_code: int | None = None
            try:
                agent_proc = subprocess.run(
                    agent_argv,
                    cwd=wt,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=agent_timeout,
                    check=False,
                )
                agent_exit_code = agent_proc.returncode
            except subprocess.TimeoutExpired:
                agent_timed_out = True
            agent_s = round(time.monotonic() - at0, 2)
            if agent_timed_out:
                ver_ok, ver_s, steps = False, 0.0, []
            else:
                _sync_verifier_files(root, wt, task)
                _refresh_cloned_deps(root, wt)
                ver_ok, ver_s, steps = _run_verifiers(wt, task["verify_commands"], env)
                if bypass_baseline is not None and (
                    bypass_step := _check_arch_bypasses(wt, bypass_baseline)
                ):
                    steps.append(bypass_step)
                    ver_ok = False
            meta = _load_metrics(metrics_file)
            passed = (not agent_timed_out) and agent_exit_code == 0 and ver_ok
            results.append(
                {
                    "id": task["id"],
                    "title": task["title"],
                    "category": task["category"],
                    "skill": task["skill"],
                    "base_commit": task["base_commit"],
                    "historical_fix_commit": task["historical_fix_commit"],
                    "fault_patch": task["fault_patch"],
                    "commits_verified": True,
                    "pass_at_1": 1 if passed else 0,
                    "turns": _parse_optional_turns(meta),
                    "agent_duration_s": agent_s,
                    "verify_duration_s": ver_s,
                    "token_cost_usd": _parse_optional_cost(meta),
                    "agent_exit_code": agent_exit_code,
                    "agent_timed_out": agent_timed_out,
                    "steps": steps,
                }
            )
    return _build_report(
        root,
        "agent-trajectory-run",
        results,
        skills_enabled=not disable_skills,
    )


def render_markdown(report: dict[str, Any]) -> str:
    is_audit = report["mode"] == "suite-integrity-audit"
    lines = [
        "# Ditto Local Trajectory-Level Agent Eval Report",
        "",
        f"- Mode: `{report['mode']}`",
        f"- Evaluated at (UTC): `{report['evaluated_at_utc']}`",
        f"- Repository HEAD: `{report['head_commit']}`",
    ]
    dur_line = f"- Total verify duration: **{report['total_verify_duration_s']:.2f}s**"
    if is_audit:
        passed, total = report["passed_count"], report["task_count"]
        lines.extend(
            [
                f"- Suite Integrity: **{passed}/{total}**"
                f" (faulty_fail={report['faulty_fail_count']}/{total},"
                f" gold_pass={report['gold_pass_count']}/{total})",
                "- Live Agent Pass@1: `N/A` (use `--run-cmd` to benchmark a model)",
                dur_line,
                "",
                "| Task ID | Category | Skill | Historical Fix | Faulty Fails | "
                "Gold Passes | Verify (s) |",
                "| --- | --- | --- | --- | :---: | :---: | ---: |",
            ]
        )
        for r in report["results"]:
            lines.append(
                f"| `{r['id']}` | `{r['category']}` | `{r['skill']}` "
                f"| `{r['historical_fix_commit'][:9]}` "
                f"| {'PASS' if r['faulty_failed'] else 'FAIL'} "
                f"| {'PASS' if r['gold_passed'] else 'FAIL'} "
                f"| {r['verify_duration_s']:.2f} |"
            )
    else:
        skills_label = "enabled" if report.get("skills_enabled", True) else "disabled"
        lines.extend(
            [
                f"- Project Skills: `{skills_label}`",
                f"- Pass@1: **{report['passed_count']}/{report['task_count']}** "
                f"({report['pass_at_1_rate']:.1%})",
                dur_line,
                "",
                "| Task ID | Category | Skill | Historical Fix | Pass@1 | Turns | "
                "Verify (s) | Token Cost ($) |",
                "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for r in report["results"]:
            turns_str = str(r["turns"]) if r["turns"] is not None else "N/A"
            cost_str = (
                f"{r['token_cost_usd']:.4f}"
                if r["token_cost_usd"] is not None
                else "N/A"
            )
            lines.append(
                f"| `{r['id']}` | `{r['category']}` | `{r['skill']}` "
                f"| `{r['historical_fix_commit'][:9]}` "
                f"| {r['pass_at_1']} | {turns_str} | {r['verify_duration_s']:.2f} "
                f"| {cost_str} |"
            )
    lines.extend(["", "## Verification Commands & Provenance", ""])
    for r in report["results"]:
        ok = r["suite_integrity_ok"] if is_audit else bool(r["pass_at_1"])
        status = (
            "TIMEOUT"
            if (not is_audit and r.get("agent_timed_out"))
            else ("PASS" if ok else "FAIL")
        )
        lines.append(f"### `{r['id']}` — {r['title']} ({status})")
        lines.append("")
        if is_audit:
            for step in r["fault_steps"]:
                lines.append(
                    f"- [faulty] `{step['command']}` -> exit `{step['exit_code']}` "
                    f"in `{step['duration_s']:.2f}s`"
                )
        for step in r["steps"]:
            tag = "[gold] " if is_audit else ""
            lines.append(
                f"- {tag}`{step['command']}` -> exit `{step['exit_code']}` "
                f"in `{step['duration_s']:.2f}s`"
            )
        lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    p.add_argument("--task", action="append", default=[], help="Filter by task ID")
    p.add_argument("--list", action="store_true", help="List tasks and exit")
    p.add_argument(
        "--verify-baseline",
        action="store_true",
        help="Verify every task fails on fault_patch and passes on gold in worktrees",
    )
    p.add_argument(
        "--run-cmd",
        default=None,
        help="Run local agent CLI command template inside isolated worktree",
    )
    p.add_argument(
        "--agent-timeout",
        type=int,
        default=600,
        help="Hard per-task wall-clock timeout in seconds for --run-cmd (default: 600)",
    )
    p.add_argument(
        "--disable-skills",
        action="store_true",
        help="Remove .agents/skills/ before committing baseline for A/B control runs",
    )
    p.add_argument("--json-out", type=Path, default=None)
    p.add_argument("--md-out", type=Path, default=None)
    args = p.parse_args(argv)
    if args.agent_timeout < 1:
        p.error("--agent-timeout must be >= 1")

    tasks = load_tasks(args.manifest)
    if args.task:
        wanted = set(args.task)
        tasks = [t for t in tasks if t["id"] in wanted]
        if not tasks:
            print(f"No matching tasks for: {sorted(wanted)}", file=sys.stderr)
            return 2

    if args.list:
        for t in tasks:
            print(
                f"{t['id']:38s} [{t['category']}] "
                f"hist={t['historical_fix_commit'][:9]}  {t['title']}"
            )
        return 0

    if not args.verify_baseline and not args.run_cmd:
        p.error("specify one of --list, --verify-baseline, or --run-cmd")

    report = (
        run_trajectory(
            REPO_ROOT,
            args.manifest,
            tasks,
            args.run_cmd,
            agent_timeout=args.agent_timeout,
            disable_skills=bool(args.disable_skills),
        )
        if args.run_cmd
        else run_suite_audit(REPO_ROOT, args.manifest, tasks)
    )
    md = render_markdown(report)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(md, encoding="utf-8")
    print(md)
    return 0 if report["passed_count"] == report["task_count"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
