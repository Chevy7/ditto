#!/usr/bin/env python3
"""Read-only domain-semantic and package-structure checks for Ditto.

Physical import boundaries live in ``tach.toml`` (``task tach-check``); dependency
isolation and re-export hygiene live in ``tooling/quality/package_hygiene.py``.
"""

from __future__ import annotations

import argparse
import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC_ROOTS = [ROOT / "packages", ROOT / "apps" / "backend"]
EXECUTION_SIMULATION_OWNERSHIP_TERMS = (
    "BacktestBrokerage",
    "BrokerageModel",
    "AShareFillModel",
    "SimpleFillModel",
    "ClosingAuctionFillModel",
    "AShareSettlementModel",
    "SimpleSettlementModel",
    "FixedBpsSlippage",
    "VolumeShareSlippage",
)
EXECUTION_SQLITE_LEGACY_STORAGE_PREFIX = (
    "packages/execution/src/ditto_execution/storage/sqlite/legacy/"
)
PROCESS_PROVIDER_SOURCE_PATH = (
    "packages/application/src/ditto_application/providers_process.py"
)
_SKIP_DIRS = ("__pycache__", ".pixi", ".venv", ".egg-info", "egg-info")


def iter_source_files() -> list[Path]:
    """Collect all Python source files under SRC_ROOTS."""
    return sorted(p for root in SRC_ROOTS for p in root.glob("**/src/**/*.py"))


def _parse_ast(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _iter_repo_pkg_dirs(root: Path = ROOT) -> list[tuple[Path, str]]:
    pkgs_root, backend = root / "packages", root / "apps" / "backend"
    pkgs: list[tuple[Path, str]] = []
    if pkgs_root.is_dir():
        pkgs = [(d, d.name) for d in sorted(pkgs_root.iterdir()) if d.is_dir()]
    return [*pkgs, (backend, "apps")] if backend.is_dir() else pkgs


def check_missing_init_py() -> list[str]:
    """Check for Python directories under src/ that lack __init__.py."""
    return [
        f"{d.relative_to(ROOT)}: missing __init__.py"
        for root in SRC_ROOTS
        for src in root.glob("**/src")
        for d in src.rglob("*")
        if d.is_dir()
        and not any(tok in d.name for tok in _SKIP_DIRS)
        and not (d / "__init__.py").exists()
        and any(d.glob("*.py"))
    ]


def check_missing_dunder_all(root: Path = ROOT) -> list[str]:
    """Check that every src ``__init__.py`` declares an explicit ``__all__``."""
    errors: list[str] = []
    for pkg_dir, _ in _iter_repo_pkg_dirs(root):
        if not (src_dir := pkg_dir / "src").is_dir():
            continue
        for init_file in sorted(src_dir.rglob("__init__.py")):
            if "__pycache__" in init_file.parts:
                continue
            tree = _parse_ast(init_file.read_text(encoding="utf-8"))
            if tree is None:
                errors.append(f"{init_file.relative_to(root)}: cannot parse module")
            elif not any(
                (
                    isinstance(n, ast.Assign)
                    and any(getattr(t, "id", "") == "__all__" for t in n.targets)
                )
                or (
                    isinstance(n, ast.AnnAssign)
                    and getattr(n.target, "id", "") == "__all__"
                )
                for n in tree.body
            ):
                errors.append(
                    f"{init_file.relative_to(root)}: missing __all__ declaration"
                )
    return errors


def check_execution_no_simulation_ownership(source: str, rel_path: str) -> list[str]:
    """Check execution source does not own backtest simulation names."""
    if "/tests/" in rel_path or "ditto_execution" not in rel_path:
        return []
    return [
        f"{rel_path}: execution owns backtest simulation term {term!r}"
        for term in EXECUTION_SIMULATION_OWNERSHIP_TERMS
        if term in source
    ]


def check_execution_sqlite_legacy_not_extension_point(rel_path: str) -> list[str]:
    """Check execution sqlite legacy storage does not grow permanent modules."""
    if not rel_path.startswith(EXECUTION_SQLITE_LEGACY_STORAGE_PREFIX):
        return []
    tail = "extension point; use ditto_execution.storage.sqlite.account_journal"
    return [f"{rel_path}: execution sqlite legacy storage is not a permanent {tail}"]


def is_application_provider_module_path(rel_path: str) -> bool:
    """Return whether a source path is an application provider module."""
    path = Path(rel_path)
    return (
        path.parent.as_posix() == "packages/application/src/ditto_application"
        and path.suffix == ".py"
        and (path.name == "providers.py" or path.name.startswith("providers_"))
    )


def _os_env_names(tree: ast.AST) -> tuple[set[str], set[str], set[str]]:
    os_names: set[str] = set()
    env_names: set[str] = set()
    getenv_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            os_names.update(a.asname or a.name for a in node.names if a.name == "os")
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                if alias.name == "environ":
                    env_names.add(alias.asname or alias.name)
                elif alias.name == "getenv":
                    getenv_names.add(alias.asname or alias.name)
    return os_names, env_names, getenv_names


def _env_expr(node: ast.AST, os_names: set[str], env_names: set[str]) -> str | None:
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "environ"
        and getattr(node.value, "id", None) in os_names
    ):
        return "os.environ"
    if (
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in env_names
    ):
        return "environ"
    return None


def _env_read_kind(
    node: ast.AST,
    names: tuple[set[str], set[str], set[str]],
    parents: dict[ast.AST, ast.AST],
) -> str | None:
    os_names, env_names, getenv_names = names
    kind: str | None = None
    if isinstance(node, ast.Subscript):
        kind = _env_expr(node.value, os_names, env_names)
    elif isinstance(node, ast.Call):
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id in getenv_names:
            kind = "getenv"
        elif isinstance(fn, ast.Attribute):
            base = _env_expr(fn.value, os_names, env_names)
            if fn.attr == "get" and base:
                kind = f"{base}.get"
            elif fn.attr == "getenv" and getattr(fn.value, "id", None) in os_names:
                kind = "os.getenv"
            else:
                kind = base
    else:
        parent = parents.get(node)
        if not (
            isinstance(parent, ast.Subscript | ast.Attribute) and parent.value is node
        ):
            kind = _env_expr(node, os_names, env_names)
    return kind


def check_application_provider_no_environment_reads(
    source: str, rel_path: str
) -> list[str]:
    """Check application provider modules do not read process environment."""
    if (
        not is_application_provider_module_path(rel_path)
        or (tree := _parse_ast(source)) is None
    ):
        return []
    names = _os_env_names(tree)
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    tail = "route configuration through apps/platform settings"
    return [
        f"{rel_path}: application provider reads environment via {kind}; {tail}"
        for node in ast.walk(tree)
        if (kind := _env_read_kind(node, names, parents)) is not None
    ]


def check_process_provider_wiring_only(source: str, rel_path: str) -> list[str]:
    """Reject public behavior classes declared in the process DI provider."""
    if rel_path != PROCESS_PROVIDER_SOURCE_PATH or (tree := _parse_ast(source)) is None:
        return []
    head = f"{rel_path}: application process provider declares behavior class"
    tail = "move behavior to its owning query, builder, or process adapter module"
    return [
        f"{head} {n.name!r}; {tail}"
        for n in tree.body
        if isinstance(n, ast.ClassDef)
        and not n.name.startswith("_")
        and n.name != "AppProcessProvider"
    ]


def check_runtime_package_versions_removed(root: Path = ROOT) -> list[str]:
    """Check package roots do not duplicate package metadata as __version__."""
    errors: list[str] = []
    suffix = "use package metadata instead"
    for pkg_dir, pkg_name in _iter_repo_pkg_dirs(root):
        pkg_root = pkg_dir / "src" / f"ditto_{pkg_name.replace('-', '_')}"
        if not pkg_root.is_dir():
            continue
        if (ver := pkg_root / "_version.py").exists():
            errors.append(
                f"{ver.relative_to(root)}: remove runtime _version.py; {suffix}"
            )
        init = pkg_root / "__init__.py"
        if init.exists() and "__version__" in init.read_text(encoding="utf-8"):
            errors.append(
                f"{init.relative_to(root)}: remove runtime __version__; {suffix}"
            )
    if (pyproject := root / "pyproject.toml").exists():
        cfg = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        vfiles = cfg.get("tool", {}).get("commitizen", {}).get("version_files", [])
        bad = [
            str(e) for e in vfiles if "__version__" in str(e) or "_version.py" in str(e)
        ]
        if bad:
            prefix = "pyproject.toml: commitizen version_files must not manage"
            errors.append(f"{prefix} runtime package versions {bad}")
    return errors


def _check_per_file() -> list[str]:
    errors: list[str] = []
    for path in iter_source_files():
        if any(p in path.parts for p in ("__pycache__", ".pixi", ".venv")):
            continue
        try:
            src = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = str(path.relative_to(ROOT))
        errors.extend(check_execution_no_simulation_ownership(src, rel))
        errors.extend(check_execution_sqlite_legacy_not_extension_point(rel))
        errors.extend(check_application_provider_no_environment_reads(src, rel))
        errors.extend(check_process_provider_wiring_only(src, rel))
    return errors


def main() -> int:
    """Run domain-semantic architecture smell checks."""
    parser = argparse.ArgumentParser(description="Architecture smell checks for Ditto")
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose output")
    verbose = parser.parse_args().verbose
    checks = (
        (check_missing_init_py(), "[OK] All package directories have __init__.py"),
        (check_missing_dunder_all(ROOT), "[OK] All src __init__.py declare __all__"),
        (_check_per_file(), "[OK] Per-file semantic checks passed"),
        (check_runtime_package_versions_removed(ROOT), "[OK] No runtime __version__"),
    )
    errors = [err for found, _ in checks for err in found]
    if verbose:
        for found, ok_msg in checks:
            if not found:
                print(ok_msg)
    if errors:
        print("\nArchitecture smell check failed:\n")
        print("\n".join(f"  {e}" for e in errors))
        print(f"\nTotal issues: {len(errors)}")
        return 1
    print("Architecture smell check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
