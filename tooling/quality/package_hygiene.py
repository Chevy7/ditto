"""
Bidirectional package metadata and cross-package re-export hygiene checks.

Empirical ``tach check-external`` evaluation (Batch 5B-2 / local-180 §3.2):
    ``tach 0.35.3 check-external`` was benchmarked against this 12-package
    monorepo and cannot replace these checks without gate regressions:
    (1) it fails on ``try: import keyring except ImportError:`` optional guards
        (``apps/backend/src/ditto_apps/registry/infra/config.py:148``);
    (2) it does not check unused declared external dependencies bidirectionally;
    (3) it does not map ``opentelemetry.{,sdk,exporter.otlp.proto.http}``
        namespace subpackages or exclude ``testing.py`` helpers; and
    (4) it does not check internal ``ditto-*`` metadata sync or cross-package
        re-export shims.

Enforces those exact boundaries in a single AST pass per file:
1. Cross-package public re-export detection (``__all__``, pure shim modules,
   and strict private-import leaf scopes) plus stale exception detection.
2. Internal ``ditto-*`` ``pyproject.toml`` dependency synchronization.
3. Bidirectional external runtime dependency verification across all 12
   workspace packages.

Usage:
    python -m tooling.quality.package_hygiene
    python -m tooling.quality.package_hygiene --verbose
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_IMPORT_TO_PKG: dict[str, str] = {
    "ditto_kernel": "kernel",
    "ditto_platform": "platform",
    "ditto_data": "data",
    "ditto_features": "features",
    "ditto_strategy": "strategy",
    "ditto_portfolio": "portfolio",
    "ditto_risk": "risk",
    "ditto_execution": "execution",
    "ditto_backtest": "backtest",
    "ditto_analysis": "analysis",
    "ditto_application": "application",
    "ditto_apps": "apps",
}

_PKG_TO_DEP = {v: f"ditto-{v}" for v in _IMPORT_TO_PKG.values()}

_EXTERNAL_IMPORT_TO_DEP: dict[str, str] = {
    "cachebox": "cachebox",
    "click": "click",
    "cvxpy": "cvxpy",
    "dishka": "dishka",
    "dotenv": "python-dotenv",
    "filelock": "filelock",
    "fastapi": "fastapi",
    "granian": "granian",
    "httpx": "httpx",
    "jinja2": "jinja2",
    "keyring": "keyring",
    "limits": "limits",
    "loguru": "loguru",
    "numpy": "numpy",
    "opentelemetry": "opentelemetry-api",
    "orjson": "orjson",
    "pandas": "pandas",
    "polars": "polars",
    "prefect": "prefect",
    "pydantic": "pydantic",
    "pydantic_settings": "pydantic-settings",
    "rich": "rich",
    "scipy": "scipy",
    "starlette": "starlette",
    "structlog": "structlog",
    "tenacity": "tenacity",
    "typer": "typer",
    "typing_extensions": "typing-extensions",
    "xxhash": "xxhash",
    "yaml": "PyYAML",
}

_EXTERNAL_IMPORT_PREFIX_TO_DEP: tuple[tuple[str, str], ...] = (
    (
        "opentelemetry.exporter.otlp.proto.http",
        "opentelemetry-exporter-otlp-proto-http",
    ),
    ("opentelemetry.sdk", "opentelemetry-sdk"),
    ("opentelemetry", "opentelemetry-api"),
)

_STDLIB_MODULES = frozenset(sys.stdlib_module_names) | frozenset(
    sys.builtin_module_names
)
_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)")

# Exact cross-package export exceptions only. Every entry must include a
# design-boundary reason in the value before it is added here.
ALLOWED_CROSS_PACKAGE_EXPORTS: dict[tuple[str, str, str], str] = {}
_MIN_PACKAGE_SOURCE_PARTS = 4

# Leaf public surfaces that have been hardened to expose only local symbols.
# Cross-package dependencies in these files must be imported as private
# implementation aliases, even when they are not listed in __all__.
STRICT_PRIVATE_CROSS_IMPORT_PREFIXES = (
    "packages/execution/src/ditto_execution/reality/",
    "packages/features/src/ditto_features/models/",
)


@dataclass(frozen=True)
class CrossPackageExport:
    """A public symbol exported from a package that does not own it."""

    path: str
    exported_name: str
    imported_from: str
    owner_package: str
    source_package: str


def iter_repo_pkg_dirs(root: Path = ROOT) -> list[tuple[Path, str]]:
    """Return ``(pkg_dir, logical_pkg_name)`` for all workspace Python packages."""
    result: list[tuple[Path, str]] = []
    packages_root = root / "packages"
    if packages_root.is_dir():
        for pkg_dir in sorted(packages_root.iterdir()):
            if pkg_dir.is_dir():
                result.append((pkg_dir, pkg_dir.name))
    backend_dir = root / "apps" / "backend"
    if backend_dir.is_dir():
        result.append((backend_dir, "apps"))
    return result


def _parse_python_file(path: Path) -> ast.Module | None:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if "import" not in source and "__all__" not in source:
        return ast.Module(body=[], type_ignores=[])
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _owner_package_for_source(path: Path, root: Path) -> str | None:
    try:
        rel_path = path.relative_to(root)
    except ValueError:
        return None
    if len(rel_path.parts) < _MIN_PACKAGE_SOURCE_PARTS:
        return None
    if rel_path.parts[0] == "packages" and rel_path.parts[2] == "src":
        return rel_path.parts[1]
    if (
        rel_path.parts[0] == "apps"
        and rel_path.parts[1] == "backend"
        and rel_path.parts[2] == "src"
    ):
        return "apps"
    return None


def _is_all_target(target: ast.expr) -> bool:
    return isinstance(target, ast.Name) and target.id == "__all__"


def _literal_all_names(value: ast.expr) -> set[str]:
    if not isinstance(value, (ast.List, ast.Tuple)):
        return set()
    return {
        elt.value
        for elt in value.elts
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
    }


def _all_assignment_value(node: ast.stmt) -> ast.expr | None:
    if isinstance(node, ast.Assign) and any(
        _is_all_target(target) for target in node.targets
    ):
        return node.value
    if isinstance(node, ast.AnnAssign) and _is_all_target(node.target):
        return node.value
    return None


def _collect_literal_all_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        value = _all_assignment_value(node)
        if value is not None:
            names.update(_literal_all_names(value))
    return names


def _is_all_assignment(node: ast.stmt) -> bool:
    if isinstance(node, ast.Assign):
        return any(_is_all_target(target) for target in node.targets)
    if isinstance(node, ast.AnnAssign):
        return _is_all_target(node.target)
    return False


def _is_module_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _is_pure_import_export_shim(tree: ast.Module) -> bool:
    for node in tree.body:
        if _is_module_docstring(node):
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            continue
        if _is_all_assignment(node):
            continue
        return False
    return True


def _cross_package_imports(
    tree: ast.Module,
    owner_package: str,
) -> list[tuple[str, str, str]]:
    imports: list[tuple[str, str, str]] = []
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        source_package = _IMPORT_TO_PKG.get(node.module.split(".")[0])
        if source_package is None or source_package == owner_package:
            continue
        for alias in node.names:
            if alias.name == "*":
                continue
            imports.append((alias.asname or alias.name, node.module, source_package))
    return imports


def _exported_cross_imports_in_tree(
    rel_path: str,
    tree: ast.Module,
    owner_package: str,
) -> list[tuple[str, str, str]]:
    """Return ``(exported_name, imported_from, source_package)`` re-exported by tree."""
    exported_names = _collect_literal_all_names(tree)
    cross_imports = _cross_package_imports(tree, owner_package)
    if not cross_imports:
        return []
    if not exported_names and _is_pure_import_export_shim(tree):
        exported_names = {name for name, _, _ in cross_imports}
    strict_private_imports = rel_path.startswith(STRICT_PRIVATE_CROSS_IMPORT_PREFIXES)
    return [
        (exported_name, imported_from, source_package)
        for exported_name, imported_from, source_package in cross_imports
        if exported_name in exported_names
        or (strict_private_imports and not exported_name.startswith("_"))
    ]


def _find_cross_package_exports_in_tree(
    path: Path,
    root: Path,
    tree: ast.Module,
    owner_package: str,
) -> list[CrossPackageExport]:
    rel_path = path.relative_to(root).as_posix()
    return [
        CrossPackageExport(
            path=rel_path,
            exported_name=exported_name,
            imported_from=imported_from,
            owner_package=owner_package,
            source_package=source_package,
        )
        for exported_name, imported_from, source_package in (
            _exported_cross_imports_in_tree(rel_path, tree, owner_package)
        )
        if (rel_path, exported_name, imported_from) not in ALLOWED_CROSS_PACKAGE_EXPORTS
    ]


def _format_cross_package_exports(exports: list[CrossPackageExport]) -> list[str]:
    ordered = sorted(
        exports,
        key=lambda item: (
            item.path,
            item.exported_name,
            item.imported_from,
            item.owner_package,
            item.source_package,
        ),
    )
    return [
        (
            f"{export.path}: cross-package re-export {export.exported_name!r} "
            f"from {export.imported_from!r} "
            f"({export.owner_package} re-exports {export.source_package})"
        )
        for export in ordered
    ]


def find_cross_package_exports(root: Path = ROOT) -> list[CrossPackageExport]:
    """Find unapproved symbols re-exported from other Ditto packages."""
    exports: list[CrossPackageExport] = []
    for pkg_dir, _ in iter_repo_pkg_dirs(root):
        src_dir = pkg_dir / "src"
        if not src_dir.is_dir():
            continue
        for path in sorted(src_dir.rglob("*.py")):
            rel_parts = path.relative_to(src_dir).parts
            if "__pycache__" in rel_parts or "tests" in rel_parts:
                continue
            owner_package = _owner_package_for_source(path, root)
            if owner_package is None:
                continue
            tree = _parse_python_file(path)
            if tree is not None:
                exports.extend(
                    _find_cross_package_exports_in_tree(path, root, tree, owner_package)
                )

    return sorted(
        exports,
        key=lambda item: (
            item.path,
            item.exported_name,
            item.imported_from,
            item.owner_package,
            item.source_package,
        ),
    )


def check_cross_package_exports(root: Path = ROOT) -> list[str]:
    """Check for unapproved cross-package re-exports."""
    return _format_cross_package_exports(find_cross_package_exports(root))


def check_stale_cross_package_exports(root: Path = ROOT) -> list[str]:
    """Fail closed when any `ALLOWED_CROSS_PACKAGE_EXPORTS` entry is missing or idle."""
    errors: list[str] = []
    for rel_path, exported_name, imported_from in sorted(ALLOWED_CROSS_PACKAGE_EXPORTS):
        file_path = root / rel_path
        if not file_path.is_file():
            errors.append(
                f"ALLOWED_CROSS_PACKAGE_EXPORTS: missing file {rel_path!r} "
                + f"for {exported_name!r}"
            )
            continue
        owner_package = _owner_package_for_source(file_path, root)
        if owner_package is None:
            errors.append(
                f"ALLOWED_CROSS_PACKAGE_EXPORTS: invalid source path {rel_path!r}"
            )
            continue
        tree = ast.parse(file_path.read_text(encoding="utf-8"))
        active = {
            (name, mod)
            for name, mod, _ in _exported_cross_imports_in_tree(
                rel_path, tree, owner_package
            )
        }
        if (exported_name, imported_from) not in active:
            errors.append(
                "ALLOWED_CROSS_PACKAGE_EXPORTS: idle exception "
                + f"({rel_path!r}, {exported_name!r}, {imported_from!r})"
            )
    return errors


def _normalize_dep_name(name: str) -> str:
    """Normalize distribution names for dependency metadata comparisons."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _read_pyproject_dependencies(pyproject: Path) -> tuple[set[str], set[str]]:
    """Return ``(raw_deps, normalized_dep_names)`` from ``project.dependencies``."""
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    raw_deps = {str(dep) for dep in data.get("project", {}).get("dependencies", [])}
    normalized = {
        _normalize_dep_name(match.group(1))
        for dep in raw_deps
        if (match := _DEP_NAME_RE.match(dep))
    }
    return raw_deps, normalized


def _package_local_top_level_modules(src_dir: Path) -> set[str]:
    """Collect import roots owned by a package's own src/ tree."""
    modules: set[str] = set()
    for child in src_dir.iterdir():
        if child.name == "__pycache__":
            continue
        if child.is_file() and child.suffix == ".py" and child.stem != "__init__":
            modules.add(child.stem)
        elif child.is_dir() and (child / "__init__.py").exists():
            modules.add(child.name)
    return modules


def _external_dependency_for_module(module: str) -> str:
    """Map an import module name to its distribution dependency name."""
    for prefix, dependency in _EXTERNAL_IMPORT_PREFIX_TO_DEP:
        if module == prefix or module.startswith(f"{prefix}."):
            return dependency
    root = module.split(".", maxsplit=1)[0]
    return _EXTERNAL_IMPORT_TO_DEP.get(root, root)


def _is_optional_import_guard(handler: ast.ExceptHandler) -> bool:
    """Return True when an except handler catches missing optional imports."""
    if any(isinstance(node, ast.Raise) for node in ast.walk(handler)):
        return False
    error = handler.type
    if error is None:
        return False
    if isinstance(error, ast.Name):
        return error.id in {"ImportError", "ModuleNotFoundError"}
    if isinstance(error, ast.Tuple):
        return any(
            isinstance(elt, ast.Name)
            and elt.id in {"ImportError", "ModuleNotFoundError"}
            for elt in error.elts
        )
    return False


def _child_stmt_suites(
    stmt: ast.stmt,
    *,
    in_optional: bool,
) -> list[tuple[list[ast.stmt], bool]]:
    """Return ``(statement_list, is_optional)`` child suites for compound statements."""
    if isinstance(stmt, ast.Try | ast.TryStar):
        body_optional = in_optional or any(
            _is_optional_import_guard(handler) for handler in stmt.handlers
        )
        suites: list[tuple[list[ast.stmt], bool]] = [(stmt.body, body_optional)]
        suites.extend((handler.body, in_optional) for handler in stmt.handlers)
        suites.append((stmt.orelse, in_optional))
        suites.append((stmt.finalbody, in_optional))
        return suites
    if isinstance(stmt, ast.Match):
        return [(case.body, in_optional) for case in stmt.cases]
    return [
        (nested, in_optional)
        for attr in ("body", "orelse")
        if isinstance(nested := getattr(stmt, attr, None), list)
    ]


@dataclass
class _ImportBuckets:
    pkg_name: str
    local_modules: set[str]
    internal: set[str]
    ext_required: set[str]
    ext_all: set[str]
    collect_external: bool = True


def _record_module(
    module: str,
    buckets: _ImportBuckets,
    *,
    in_optional: bool,
) -> None:
    root = module.split(".", maxsplit=1)[0]
    internal_pkg = _IMPORT_TO_PKG.get(root)
    if internal_pkg is not None:
        if internal_pkg != buckets.pkg_name:
            buckets.internal.add(_PKG_TO_DEP[internal_pkg])
        return
    if (
        not buckets.collect_external
        or root in buckets.local_modules
        or root in _STDLIB_MODULES
        or root == "__future__"
        or root.startswith("ditto_")
    ):
        return
    dep = _external_dependency_for_module(module)
    buckets.ext_all.add(dep)
    if not in_optional:
        buckets.ext_required.add(dep)


def _collect_stmt_imports(
    stmts: list[ast.stmt],
    buckets: _ImportBuckets,
    *,
    in_optional: bool = False,
) -> None:
    """Walk only statement suites (never expression subtrees) in one pass."""
    for stmt in stmts:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                _record_module(alias.name, buckets, in_optional=in_optional)
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.level == 0 and stmt.module is not None:
                _record_module(stmt.module, buckets, in_optional=in_optional)
        else:
            for child_stmts, child_optional in _child_stmt_suites(
                stmt, in_optional=in_optional
            ):
                _collect_stmt_imports(child_stmts, buckets, in_optional=child_optional)


def _external_imports_pair_in_file(
    path: Path,
    local_modules: set[str],
) -> tuple[set[str], set[str]]:
    """Return ``(required_deps, all_deps)`` from one Python source file in one pass."""
    tree = _parse_python_file(path)
    if tree is None:
        return set(), set()
    buckets = _ImportBuckets(
        pkg_name="",
        local_modules=local_modules,
        internal=set(),
        ext_required=set(),
        ext_all=set(),
    )
    _collect_stmt_imports(tree.body, buckets)
    return buckets.ext_required, buckets.ext_all


def _external_imports_in_file(
    path: Path,
    local_modules: set[str],
    *,
    include_optional: bool = False,
) -> set[str]:
    """Scan direct external import roots from one Python source file."""
    required, all_used = _external_imports_pair_in_file(path, local_modules)
    return all_used if include_optional else required


def _is_external_runtime_import_source(path: Path, src_dir: Path) -> bool:
    """Return whether a source file under ``src_dir`` contributes runtime deps."""
    rel_parts = path.relative_to(src_dir).parts
    return (
        "__pycache__" not in rel_parts
        and "tests" not in rel_parts
        and (path.name != "testing.py")
    )


def _scan_external_pkg_imports_pair(src_dir: Path) -> tuple[set[str], set[str]]:
    """Scan ``(required, all_used)`` external runtime dependencies in one pass."""
    local_modules = _package_local_top_level_modules(src_dir)
    required: set[str] = set()
    all_used: set[str] = set()
    for py_file in sorted(src_dir.rglob("*.py")):
        if not _is_external_runtime_import_source(py_file, src_dir):
            continue
        file_req, file_all = _external_imports_pair_in_file(py_file, local_modules)
        required.update(file_req)
        all_used.update(file_all)
    return required, all_used


def _scan_external_pkg_imports(
    src_dir: Path,
    *,
    include_optional: bool = False,
) -> set[str]:
    """Scan direct runtime external dependencies imported from a package's src/."""
    required, all_used = _scan_external_pkg_imports_pair(src_dir)
    return all_used if include_optional else required


def _scan_pkg_imports(src_dir: Path, pkg_name: str) -> set[str]:
    """Scan actual internal ditto-* imports from a package's src/."""
    buckets = _ImportBuckets(
        pkg_name=pkg_name,
        local_modules=set(),
        internal=set(),
        ext_required=set(),
        ext_all=set(),
        collect_external=False,
    )
    for py_file in src_dir.rglob("*.py"):
        if "__pycache__" in py_file.relative_to(src_dir).parts:
            continue
        tree = _parse_python_file(py_file)
        if tree is not None:
            _collect_stmt_imports(tree.body, buckets)
    return buckets.internal


def _check_pkg_internal_errors(
    pyproject: Path,
    root: Path,
    actual_internal: set[str],
    raw_declared: set[str],
) -> list[str]:
    errors: list[str] = []
    missing = actual_internal - raw_declared
    stale = (
        raw_declared
        - actual_internal
        - {d for d in raw_declared if not d.startswith("ditto-")}
    )
    if missing:
        errors.append(
            f"{pyproject.relative_to(root)}: missing dependencies {sorted(missing)}"
        )
    if stale:
        errors.append(
            f"{pyproject.relative_to(root)}: stale dependencies {sorted(stale)}"
        )
    return errors


def _check_pkg_external_errors(
    pyproject: Path,
    root: Path,
    required_ext: set[str],
    all_ext: set[str],
    normalized_declared: set[str],
) -> list[str]:
    errors: list[str] = []
    all_imported = {_normalize_dep_name(dep) for dep in all_ext}
    declared_ext = {dep for dep in normalized_declared if not dep.startswith("ditto-")}
    missing = [
        dep
        for dep in sorted(required_ext)
        if _normalize_dep_name(dep) not in declared_ext
    ]
    unused = [dep for dep in sorted(declared_ext) if dep not in all_imported]
    if missing:
        errors.append(
            f"{pyproject.relative_to(root)}: "
            + f"missing external runtime dependencies {missing}"
        )
    if unused:
        errors.append(
            f"{pyproject.relative_to(root)}: "
            + f"unused external runtime dependencies {unused}"
        )
    return errors


def check_package_metadata(root: Path = ROOT) -> list[str]:
    """Check pyproject.toml internal ditto-* deps match actual source imports."""
    errors: list[str] = []
    for pkg_dir, pkg_name in iter_repo_pkg_dirs(root):
        pyproject = pkg_dir / "pyproject.toml"
        src_dir = pkg_dir / "src"
        if not pyproject.exists() or not src_dir.is_dir():
            continue
        raw_declared, _ = _read_pyproject_dependencies(pyproject)
        errors.extend(
            _check_pkg_internal_errors(
                pyproject, root, _scan_pkg_imports(src_dir, pkg_name), raw_declared
            )
        )
    return errors


def check_external_package_metadata(root: Path = ROOT) -> list[str]:
    """Check package pyproject.toml external deps bidirectionally."""
    errors: list[str] = []
    for pkg_dir, _ in iter_repo_pkg_dirs(root):
        pyproject = pkg_dir / "pyproject.toml"
        src_dir = pkg_dir / "src"
        if not pyproject.exists() or not src_dir.is_dir():
            continue
        required, raw_all_imported = _scan_external_pkg_imports_pair(src_dir)
        _, normalized_declared = _read_pyproject_dependencies(pyproject)
        errors.extend(
            _check_pkg_external_errors(
                pyproject,
                root,
                required,
                raw_all_imported,
                normalized_declared,
            )
        )
    return errors


def _run_all_checks_single_pass(
    root: Path = ROOT,
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Parse each workspace Python file once to run all hygiene checks."""
    cross_exports: list[CrossPackageExport] = []
    internal_errors: list[str] = []
    external_errors: list[str] = []

    for pkg_dir, pkg_name in iter_repo_pkg_dirs(root):
        src_dir = pkg_dir / "src"
        if not src_dir.is_dir():
            continue
        local_modules = _package_local_top_level_modules(src_dir)
        internal_set: set[str] = set()
        ext_req: set[str] = set()
        ext_all: set[str] = set()

        for path in sorted(src_dir.rglob("*.py")):
            rel_parts = path.relative_to(src_dir).parts
            if "__pycache__" in rel_parts:
                continue
            tree = _parse_python_file(path)
            if tree is None:
                continue
            if "tests" not in rel_parts:
                owner = _owner_package_for_source(path, root)
                if owner is not None:
                    cross_exports.extend(
                        _find_cross_package_exports_in_tree(path, root, tree, owner)
                    )
            buckets = _ImportBuckets(
                pkg_name=pkg_name,
                local_modules=local_modules,
                internal=internal_set,
                ext_required=ext_req,
                ext_all=ext_all,
                collect_external=_is_external_runtime_import_source(path, src_dir),
            )
            _collect_stmt_imports(tree.body, buckets)

        pyproject = pkg_dir / "pyproject.toml"
        if pyproject.exists():
            raw_deps, norm_deps = _read_pyproject_dependencies(pyproject)
            internal_errors.extend(
                _check_pkg_internal_errors(pyproject, root, internal_set, raw_deps)
            )
            external_errors.extend(
                _check_pkg_external_errors(pyproject, root, ext_req, ext_all, norm_deps)
            )

    return (
        _format_cross_package_exports(cross_exports),
        check_stale_cross_package_exports(root),
        internal_errors,
        external_errors,
    )


def _collect(errors: list[str], new: list[str], ok_msg: str, verbose: bool) -> None:
    if new:
        errors.extend(new)
    elif verbose:
        print(ok_msg)


def main(argv: list[str] | None = None) -> int:
    """Run package metadata and cross-package re-export hygiene checks."""
    parser = argparse.ArgumentParser(
        prog="python -m tooling.quality.package_hygiene",
        description="Package metadata and cross-package re-export hygiene checks.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print verbose output including passing checks",
    )
    args = parser.parse_args(argv)

    reexport_errs, stale_errs, internal_errs, external_errs = (
        _run_all_checks_single_pass(ROOT)
    )
    errors: list[str] = []
    _collect(
        errors, reexport_errs, "[OK] No cross-package re-exports found", args.verbose
    )
    _collect(
        errors,
        stale_errs,
        "[OK] Cross-package export exceptions are active and non-idle",
        args.verbose,
    )
    _collect(
        errors,
        internal_errs,
        "[OK] Package metadata matches internal source imports",
        args.verbose,
    )
    _collect(
        errors,
        external_errs,
        "[OK] Package metadata declares external runtime imports",
        args.verbose,
    )

    if errors:
        print("\nPackage hygiene check failed:\n")
        for error in errors:
            print(f"  {error}")
        print(f"\nTotal issues: {len(errors)}")
        return 1

    print("Package hygiene check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
