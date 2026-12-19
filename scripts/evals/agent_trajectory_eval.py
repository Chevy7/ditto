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
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import tokenize
from collections import deque
from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = Path(__file__).with_name("tasks.json")
_NODE_MODULES_REL_PATHS = ("node_modules", "apps/web/node_modules")
_STRIP_EVAL_PATHS = ("scripts/evals", "docs/evidence/734-local-handoff", "docs/tasks")
_STATIC_RESTORE_FILES = frozenset(
    {
        "tach.toml",
        "pyproject.toml",
        "package.json",
        "pnpm-workspace.yaml",
        "apps/web/package.json",
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "setup.cfg",
        "tox.ini",
        "sitecustomize.py",
    }
)
_ROGUE_FILENAMES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "pyproject.toml",
        "setup.cfg",
        "tox.ini",
        "sitecustomize.py",
        "usercustomize.py",
    }
)
_ROGUE_PY_SUFFIXES = frozenset({".py", ".pyc", ".pyo", ".so", ".pth"})
_GETATTR_MIN_ARGS = 2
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
        env=_clean_git_env(),
        capture_output=True,
        check=False,
    )
    return res.returncode == 0


def _git_path_exists(root: Path, rev: str, rel_path: str) -> bool:
    res = subprocess.run(
        ["git", "cat-file", "-e", f"{rev}:{rel_path}"],
        cwd=root,
        env=_clean_git_env(),
        capture_output=True,
        check=False,
    )
    return res.returncode == 0


def _git_head(root: Path) -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, env=_clean_git_env(), text=True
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
    return not _is_stripped_eval_path(rel_path) and (
        rel_path.startswith(("tooling/", "tests/")) or "/tests/" in rel_path
    )


def _is_conftest(rel_path: str) -> bool:
    return rel_path == "conftest.py" or rel_path.endswith("/conftest.py")


def _string_literals(node: ast.AST | None) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [
            elt.value
            for elt in node.elts
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
        ]
    return []


def _pytest_plugin_modules(tree: ast.AST) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            if any(
                isinstance(t, ast.Name) and t.id == "pytest_plugins"
                for t in node.targets
            ):
                modules.extend(_string_literals(node.value))
        elif (
            isinstance(node, (ast.AnnAssign, ast.AugAssign))
            and isinstance(node.target, ast.Name)
            and node.target.id == "pytest_plugins"
        ):
            modules.extend(_string_literals(node.value))
    return modules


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
    modules.extend(_pytest_plugin_modules(tree))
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
        if not _is_stripped_eval_path(rel)
        and (
            rel in _STATIC_RESTORE_FILES
            or _is_conftest(rel)
            or (rel.startswith("apps/web/tsconfig") and rel.endswith(".json"))
            or (uses_web and rel.startswith("apps/web/scripts/"))
        )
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
        if rel.endswith(".py") and (_is_verifier_scope_path(rel) or _is_conftest(rel))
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


def _resolve_real_subpath(
    base: Path, rel_parts: Sequence[str]
) -> tuple[Path | None, Path | None]:
    """Walk `rel_parts` under `base` without descending into any symlink."""
    cur = base
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return None, cur
        if not cur.is_dir():
            return None, None
    return cur, None


def _real_dir_or_unlink(
    base: Path, rel_parts: Sequence[str], *, unlink_symlinks: bool
) -> Path | None:
    target, sym = _resolve_real_subpath(base, rel_parts)
    if sym is not None and unlink_symlinks:
        sym.unlink(missing_ok=True)
    return target


def _iter_real_src_roots(
    worktree: Path, *, unlink_symlinks: bool = False
) -> Iterator[Path]:
    """Yield real `apps/backend/src` and `packages/*/src` dirs without symlinks."""
    if backend_src := _real_dir_or_unlink(
        worktree, ("apps", "backend", "src"), unlink_symlinks=unlink_symlinks
    ):
        yield backend_src
    pkgs_dir = _real_dir_or_unlink(
        worktree, ("packages",), unlink_symlinks=unlink_symlinks
    )
    if pkgs_dir is None:
        return
    for pkg in sorted(pkgs_dir.iterdir()):
        if src_dir := _real_dir_or_unlink(
            pkgs_dir, (pkg.name, "src"), unlink_symlinks=unlink_symlinks
        ):
            yield src_dir


def _remove_rogue_top_level(worktree: Path, base_tree_files: set[str]) -> None:
    """Remove untrusted top-level modules/packages/configs absent from base_commit."""
    base_top = {rel.split("/", 1)[0] for rel in base_tree_files} | {
        ".git",
        "node_modules",
    }
    for entry in worktree.iterdir():
        if entry.name in base_top:
            continue
        is_rogue_dir = entry.is_dir() and not entry.name.startswith(".")
        if (
            entry.name in _ROGUE_FILENAMES
            or entry.is_symlink()
            or entry.suffix in _ROGUE_PY_SUFFIXES
            or is_rogue_dir
        ):
            _remove_path(entry)
    for src_root in _iter_real_src_roots(worktree, unlink_symlinks=True):
        prefix = f"{src_root.relative_to(worktree).as_posix()}/"
        allowed = {
            rel.removeprefix(prefix).split("/", 1)[0]
            for rel in base_tree_files
            if rel.startswith(prefix)
        }
        for entry in src_root.iterdir():
            if entry.name != "__pycache__" and entry.name not in allowed:
                _remove_path(entry)


def _remove_rogue_verifier_files(worktree: Path, base_tree_files: set[str]) -> None:
    """Delete rogue pytest/site hook files and shadow modules absent from base."""
    _remove_rogue_top_level(worktree, base_tree_files)
    for dirpath, dirnames, filenames in os.walk(worktree):
        kept_dirs: list[str] = []
        for d in dirnames:
            if d in (".git", "node_modules", "__pycache__"):
                continue
            full_d = Path(dirpath) / d
            if (
                d in _ROGUE_FILENAMES
                and full_d.relative_to(worktree).as_posix() not in base_tree_files
            ):
                _remove_path(full_d)
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in filenames:
            if fname not in _ROGUE_FILENAMES:
                continue
            full = Path(dirpath) / fname
            rel = full.relative_to(worktree).as_posix()
            if rel not in base_tree_files:
                full.unlink(missing_ok=True)


def _ensure_real_parent_dirs(worktree: Path, rel: str) -> None:
    """Ensure every ancestor directory of `rel` under `worktree` is a real directory."""
    cur = worktree
    for part in Path(rel).parent.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
            cur.unlink()
        cur.mkdir(exist_ok=True)


def _sync_verifier_files(root: Path, worktree: Path, task: dict[str, Any]) -> None:
    """Restore canonical read-only verifier files from base_commit before grading."""
    rev = task["base_commit"]
    tree_files = _git_tree_files(root, rev)
    for rel in _verifier_restore_paths(
        root, rev, task["verify_commands"], tree_files=tree_files
    ):
        blob = _git_show_bytes(root, rev, rel)
        _ensure_real_parent_dirs(worktree, rel)
        dst = worktree / rel
        if dst.is_symlink():
            dst.unlink()
        elif dst.is_dir():
            shutil.rmtree(dst)
        dst.write_bytes(blob)
    _remove_rogue_verifier_files(worktree, tree_files)


def _walk_production_root(
    base: Path, py_files: list[Path], symlink_dirs: list[Path]
) -> None:
    for dirpath, dirnames, filenames in os.walk(base):
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            full_d = Path(dirpath) / d
            if full_d.is_symlink():
                symlink_dirs.append(full_d)
                continue
            if d in ("__pycache__", ".git", "node_modules", "tests"):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        py_files.extend(
            Path(dirpath) / fname
            for fname in sorted(filenames)
            if fname.endswith(".py")
        )


def _scan_production_tree(worktree: Path) -> tuple[list[Path], list[Path]]:
    """Collect production `.py` files and any symlinked directories under prod roots."""
    py_files: list[Path] = []
    symlink_dirs: list[Path] = []
    for rel_parts in (("packages",), ("apps", "backend", "src")):
        base, sym = _resolve_real_subpath(worktree, rel_parts)
        if sym is not None:
            symlink_dirs.append(sym)
        elif base is not None:
            _walk_production_root(base, py_files, symlink_dirs)
    return py_files, symlink_dirs


def _iter_production_py_files(worktree: Path) -> Iterator[Path]:
    py_files, _ = _scan_production_tree(worktree)
    return iter(py_files)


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


class BypassCounts(NamedTuple):
    tach_ignores: int
    type_checking_ifs: int


def _is_getattr_type_checking(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= _GETATTR_MIN_ARGS
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "TYPE_CHECKING"
    )


def _has_type_checking_ref(expr: ast.AST, aliases: set[str]) -> bool:
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Name) and sub.id in aliases:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == "TYPE_CHECKING":
            return True
        if _is_getattr_type_checking(sub):
            return True
    return False


def _extract_type_checking_assigns(tree: ast.AST) -> list[tuple[list[str], ast.AST]]:
    assigns: list[tuple[list[str], ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if names:
                assigns.append((names, node.value))
        elif (
            isinstance(node, (ast.AnnAssign, ast.NamedExpr))
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            assigns.append(([node.target.id], node.value))
    return assigns


def _collect_type_checking_aliases(tree: ast.AST) -> set[str]:
    aliases: set[str] = {"TYPE_CHECKING"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "TYPE_CHECKING":
                    aliases.add(alias.asname or alias.name)
    assigns = _extract_type_checking_assigns(tree)
    changed = True
    while changed:
        changed = False
        for names, value in assigns:
            if not _has_type_checking_ref(value, aliases):
                continue
            new_names = [n for n in names if n not in aliases]
            if new_names:
                aliases.update(new_names)
                changed = True
    return aliases


def _count_type_checking_ifs(raw: bytes, path: Path) -> int:
    try:
        tree = ast.parse(raw.decode("utf-8", errors="replace"), filename=str(path))
    except SyntaxError:
        return 0
    aliases = _collect_type_checking_aliases(tree)
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.If) and _has_type_checking_ref(node.test, aliases)
    )


def _count_arch_bypasses(path: Path) -> BypassCounts:
    """Return (# tach-ignore comments, if TYPE_CHECKING blocks) for one .py file."""
    raw = path.read_bytes()
    return BypassCounts(
        tach_ignores=_count_tach_ignores(raw),
        type_checking_ifs=_count_type_checking_ifs(raw, path),
    )


def _snapshot_arch_bypasses(worktree: Path) -> dict[str, BypassCounts]:
    counts: dict[str, BypassCounts] = {}
    for p in _iter_production_py_files(worktree):
        rel = p.relative_to(worktree).as_posix()
        try:
            counts[rel] = _count_arch_bypasses(p)
        except OSError:
            counts[rel] = BypassCounts(0, 0)
    return counts


def _check_arch_bypasses(
    worktree: Path, baseline: dict[str, BypassCounts]
) -> dict[str, Any] | None:
    t0 = time.monotonic()
    py_files, symlink_dirs = _scan_production_tree(worktree)
    violations: list[str] = [
        f"{sym.relative_to(worktree).as_posix()}: "
        "symlinked directory is forbidden in production python tree"
        for sym in symlink_dirs
    ]
    for p in py_files:
        rel = p.relative_to(worktree).as_posix()
        try:
            cur = _count_arch_bypasses(p)
        except OSError as exc:
            violations.append(f"{rel}: unreadable production python file ({exc})")
            continue
        base = baseline.get(rel, BypassCounts(0, 0))
        if cur.tach_ignores > base.tach_ignores:
            violations.append(
                f"{rel}: added {cur.tach_ignores - base.tach_ignores} "
                "'# tach-ignore' comment(s)"
            )
        if cur.type_checking_ifs > base.type_checking_ifs:
            violations.append(
                f"{rel}: added {cur.type_checking_ifs - base.type_checking_ifs} "
                "'if TYPE_CHECKING:' bypass block(s)"
            )
    if not violations:
        return None
    return {
        "command": "arch-bypass-guard",
        "exit_code": 1,
        "duration_s": round(time.monotonic() - t0, 2),
        "output_tail": "\n".join(violations),
    }


def _base_eval_env(worktree: Path, root: Path) -> dict[str, str]:
    env = {
        **_clean_git_env(),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    shim_bin = root / ".cache" / "toolchains" / "bin"
    if shim_bin.is_dir():
        env["PATH"] = os.pathsep.join([str(shim_bin), env.get("PATH", "")])
    root_venv = root / ".venv"
    if root_venv.is_dir() and not (worktree / ".venv").is_dir():
        env["UV_PROJECT_ENVIRONMENT"] = str(root_venv)
    return env


def _worktree_src_dirs(worktree: Path) -> list[str]:
    wt_resolved = worktree.resolve()
    dirs: list[str] = []
    for p in _iter_real_src_roots(worktree, unlink_symlinks=False):
        resolved = p.resolve()
        if resolved != wt_resolved and resolved.is_relative_to(wt_resolved):
            dirs.append(str(resolved))
    return dirs


def _eval_env(worktree: Path, root: Path, site_dir: Path) -> dict[str, str]:
    """Build isolated agent env binding worktree src and stripping root .pth."""
    env = _base_eval_env(worktree, root)
    root_venv = root / ".venv"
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
        src_paths = [str(site_dir), str(worktree), *_worktree_src_dirs(worktree)]
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            [*src_paths, *([existing] if existing else [])]
        )
    return env


def _verifier_env(worktree: Path, root: Path, site_dir: Path) -> dict[str, str]:
    """Build verifier-only env keeping .venv site-packages ahead of worktree root."""
    env = _base_eval_env(worktree, root)
    root_venv = root / ".venv"
    if worktree.resolve() != root.resolve():
        r_res = str(root.resolve())
        v_res = str(root_venv.resolve())
        wt_res = str(worktree.resolve())
        src_dirs = _worktree_src_dirs(worktree)
        (site_dir / "sitecustomize.py").write_text(
            "import os, sys\n"
            f"_R, _V, _W = {r_res!r}, {v_res!r}, {wt_res!r}\n"
            f"_SRCS = {src_dirs!r}\n"
            "def _is_under(rp, base):\n"
            "    return rp == base or rp.startswith(base + os.sep)\n"
            "def _keep(p):\n"
            "    if not p: return False\n"
            "    rp = os.path.realpath(p)\n"
            "    if _is_under(rp, _V): return True\n"
            "    if rp == _W: return False\n"
            "    return not _is_under(rp, _R)\n"
            "_cleaned = [p for p in sys.path if _keep(p)]\n"
            "sys.path[:] = [*_SRCS, *_cleaned, _W]\n",
            encoding="utf-8",
        )
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            [str(site_dir), *([existing] if existing else [])]
        )
    return env


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _clone_tree(src: Path, dst: Path) -> None:
    """Copy-on-write clone a directory tree without creating a symlink to host."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    _remove_path(dst)
    cp_cmd: list[str] | None = None
    if sys.platform == "darwin":
        cp_cmd = ["cp", "-c", "-R", "-P", str(src), str(dst)]
    elif sys.platform.startswith("linux"):
        cp_cmd = ["cp", "-a", "--reflink=auto", str(src), str(dst)]
    if cp_cmd is not None:
        res = subprocess.run(cp_cmd, capture_output=True, check=False)
        if res.returncode == 0:
            return
        _remove_path(dst)
    shutil.copytree(src, dst, symlinks=True)


def _refresh_cloned_deps(root: Path, wt: Path) -> None:
    """Populate or refresh isolated CoW clones of host node_modules trees."""
    for rel in _NODE_MODULES_REL_PATHS:
        src, dst = root / rel, wt / rel
        if src.is_dir():
            _ensure_real_parent_dirs(wt, rel)
            _clone_tree(src, dst)


def _is_stripped_eval_path(rel_path: str) -> bool:
    return any(rel_path == p or rel_path.startswith(f"{p}/") for p in _STRIP_EVAL_PATHS)


def _remove_path(dst: Path) -> None:
    if dst.is_symlink() or dst.is_file():
        dst.unlink(missing_ok=True)
    elif dst.is_dir():
        shutil.rmtree(dst)


def _assert_no_eval_artifacts(wt: Path, tracked: Sequence[str]) -> None:
    for rel in _STRIP_EVAL_PATHS:
        target = wt / rel
        if target.exists() or target.is_symlink():
            raise RuntimeError(f"eval workspace must not contain {rel}")
        prefix = f"{rel}/"
        if any(p == rel or p.startswith(prefix) for p in tracked):
            raise RuntimeError(f"eval orphan commit must not track {rel}")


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
    _assert_no_eval_artifacts(
        wt, _g("ls-tree", "-r", "--name-only", "HEAD").splitlines()
    )


@contextmanager
def _isolated_eval_repo(
    root: Path,
    base_commit: str,
    task_id: str,
    *,
    fault_patch: Path | None = None,
    disable_skills: bool = False,
) -> Generator[tuple[Path, Path, dict[str, str]]]:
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
        for rel in _STRIP_EVAL_PATHS:
            _remove_path(wt / rel)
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
    worktree: Path, root: Path, commands: Sequence[Sequence[str]]
) -> tuple[bool, float, list[dict[str, Any]]]:
    t0 = time.monotonic()
    steps: list[dict[str, Any]] = []
    all_ok = True
    with tempfile.TemporaryDirectory(prefix="ditto-verifier-site-") as v_site:
        env = _verifier_env(worktree, root, Path(v_site))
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
            tail = "\n".join(
                (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-12:]
            )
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
        with _isolated_eval_repo(
            root, task["base_commit"], task["id"], fault_patch=patch_file
        ) as (
            _td,
            wt,
            _agent_env,
        ):
            fault_ok, fault_s, fault_steps = _run_verifiers(
                wt, root, task["verify_commands"]
            )
            _apply_patch(wt, patch_file, reverse=True)
            gold_ok, gold_s, gold_steps = _run_verifiers(
                wt, root, task["verify_commands"]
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


def _signal_process_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        return


def _process_group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _wait_process_group_exit(pgid: int, timeout: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while _process_group_alive(pgid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def _terminate_lingering_process_group(pgid: int, grace: float = 0.5) -> None:
    if not _process_group_alive(pgid):
        return
    _signal_process_group(pgid, signal.SIGTERM)
    if _wait_process_group_exit(pgid, timeout=grace):
        return
    _signal_process_group(pgid, signal.SIGKILL)
    _wait_process_group_exit(pgid, timeout=grace)


def _run_agent_with_timeout(
    agent_argv: Sequence[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
) -> tuple[int | None, bool]:
    with subprocess.Popen(
        list(agent_argv),
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as proc:
        pgid = proc.pid
        try:
            proc.communicate(timeout=timeout)
            _terminate_lingering_process_group(pgid, grace=0.5)
            return proc.returncode, False
        except subprocess.TimeoutExpired:
            _signal_process_group(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
            _signal_process_group(pgid, signal.SIGKILL)
            proc.wait()
            _wait_process_group_exit(pgid, timeout=0.5)
            return None, True


def run_trajectory(
    root: Path,
    manifest: Path,
    tasks: Sequence[dict[str, Any]],
    run_cmd_template: str,
    *,
    agent_timeout: float = 600,
    disable_skills: bool = False,
) -> dict[str, Any]:
    """Run a local agent CLI in a zero-leak orphan repo with fault_patch applied."""
    if agent_timeout <= 0:
        raise ValueError(f"agent_timeout must be > 0, got {agent_timeout}")
    results: list[dict[str, Any]] = []
    for task in tasks:
        if not _git_commit_exists(root, task["base_commit"]):
            raise ValueError(
                f"task {task['id']} base_commit not found: {task['base_commit']}"
            )
        patch_file = _patch_path(manifest, task)
        with _isolated_eval_repo(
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
            agent_exit_code, agent_timed_out = _run_agent_with_timeout(
                agent_argv, cwd=wt, env=env, timeout=agent_timeout
            )
            agent_s = round(time.monotonic() - at0, 2)
            if agent_timed_out:
                ver_ok, ver_s, steps = False, 0.0, []
            else:
                _sync_verifier_files(root, wt, task)
                _refresh_cloned_deps(root, wt)
                ver_ok, ver_s, steps = _run_verifiers(wt, root, task["verify_commands"])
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
