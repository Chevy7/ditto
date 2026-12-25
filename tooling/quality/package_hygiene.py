"""Single-package dependency isolation and cross-package re-export guards."""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Final, NamedTuple

ROOT = Path(__file__).resolve().parents[2]
# Fail-closed pure-stdlib allowlist for ditto_kernel: zero third-party deps and
# zero I/O, filesystem, network, process, dynamic-import, or host-state modules.
_KERNEL_ALLOWED_IMPORTS: Final = frozenset(
    {
        "__future__",
        "abc",
        "bisect",
        "collections",
        "dataclasses",
        "datetime",
        "decimal",
        "ditto_kernel",
        "enum",
        "fractions",
        "functools",
        "itertools",
        "math",
        "numbers",
        "operator",
        "re",
        "statistics",
        "string",
        "types",
        "typing",
    }
)
_KERNEL_FORBIDDEN_CALLS: Final = frozenset({"open", "__import__"})
_STRICT = ("packages/execution/src/ditto_execution/reality/",)

# Phase G0 anti-regression ratchets (local-213 D3):
# Legacy direct-stdlib exception classes and *_v2/*_v3 modules may only shrink,
# never grow. New domain errors must inherit from DittoError (or a package subclass);
# new modules must not carry version suffixes.
_STDLIB_EXCEPTION_BASES: Final = frozenset(
    {
        "BaseException",
        "Exception",
        "KeyError",
        "LookupError",
        "OSError",
        "RuntimeError",
        "TypeError",
        "ValueError",
    }
)
_LEGACY_NON_DITTO_EXCEPTIONS: Final[frozenset[str]] = frozenset()
_VERSIONED_STEM_RE: Final = re.compile(r"_v[23](?:_|$)")
_SPRINT_CODENAME_STEM_RE: Final = re.compile(
    r"(?:^|[-_.])(?:r\d+[a-z]?|n1[a-c]|n3[a-c]|n3ab|n4[a-d]?|a[1-4][a-c]?|s\d+[a-z])(?:[-_.]|$)",
    re.IGNORECASE,
)
_TUSHARE_ADAPTER_PREFIX: Final = "packages/data/src/ditto_data/sources/tushare/"
_LEGACY_VERSIONED_MODULES: Final[frozenset[str]] = frozenset()
_LEGACY_BUSINESS_ERROR_ROUTES: Final[frozenset[str]] = frozenset()
_VAGUE_NAMESPACE_TOKENS: Final = frozenset({"helpers", "utils", "common"})
_LEGACY_VAGUE_HELPER_MODULES: Final = frozenset(
    {
        "apps/backend/src/ditto_apps/api/utils/__init__.py",
        "apps/backend/src/ditto_apps/api/utils/identifier.py",
        "apps/backend/src/ditto_apps/cli/utils/__init__.py",
        "apps/backend/src/ditto_apps/cli/utils/identifier.py",
        "apps/backend/src/ditto_apps/cli/utils/output.py",
        "apps/backend/src/ditto_apps/cli/utils/validation.py",
        "apps/backend/src/ditto_apps/models/common.py",
        "packages/application/src/ditto_application/config/helpers.py",
        "packages/data/src/ditto_data/helpers/__init__.py",
        "packages/data/src/ditto_data/helpers/adjustment.py",
        "packages/data/src/ditto_data/lake/_align/common.py",
        "packages/data/src/ditto_data/models/common.py",
        "packages/data/src/ditto_data/sources/tushare/processors/mappings/common.py",
        "packages/data/src/ditto_data/sources/tushare/utils/__init__.py",
        "packages/data/src/ditto_data/sources/tushare/utils/aimd_limiter.py",
        "packages/data/src/ditto_data/sources/tushare/utils/http_utils.py",
        "packages/data/src/ditto_data/sources/tushare/utils/pagination.py",
        "packages/data/src/ditto_data/sources/tushare/utils/rate_limiter.py",
        "packages/data/src/ditto_data/utils/__init__.py",
        "packages/data/src/ditto_data/utils/ticker_utils.py",
        "packages/data/src/ditto_data/utils/timezone_utils.py",
    }
)

# Phase G7 (local-223) single-stack logging & OTel retirement guards:
# Production business modules must use `from ditto_platform.foundation import logger`
# rather than stdlib `logging`, bare `loguru`, or retired `opentelemetry`.
_STDLIB_LOGGING_ALLOWED: Final = frozenset(
    {
        # Single stdlib -> Loguru InterceptHandler bridge.
        "packages/platform/src/ditto_platform/foundation/observability/logging.py",
        # Extra URL-token redaction filter attached to httpx's stdlib logger.
        "packages/data/src/ditto_data/sources/fred/client.py",
    }
)
_LOGURU_FACADE_PATH: Final = (
    "packages/platform/src/ditto_platform/foundation/_loguru_facade.py"
)
_DIRECT_LOGURU_ALLOWED: Final[frozenset[str]] = frozenset()
_API_ROUTES_PREFIX: Final = "apps/backend/src/ditto_apps/api/routes/"
_ALLOWED_ROUTE_PLATFORM_OBSERVABILITY_SYMBOLS: Final = frozenset(
    {
        "bind_request_id",
        "current_request_id",
        "failure_detail",
        "logger",
    }
)


class CrossPackageExport(NamedTuple):
    """Cross-package public re-export violation record."""

    path: str
    exported_name: str
    imported_from: str
    owner_package: str
    source_package: str


@lru_cache(maxsize=4096)
def _parse_py_file(path: Path, mtime_ns: int, size: int) -> ast.Module | Exception:
    _ = (mtime_ns, size)
    try:
        return ast.parse(path.read_text("utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        return exc


def _src_trees(root: Path) -> Iterator[tuple[str, str, ast.Module | Exception]]:
    resolved_root = root.resolve()
    dirs = [
        *(resolved_root / "packages").glob("*/src"),
        resolved_root / "apps/backend/src",
    ]
    for src in sorted(d for d in dirs if d.is_dir()):
        own = "apps" if src.parent.name == "backend" else src.parent.name
        for p in sorted(src.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(resolved_root).as_posix()
            try:
                st = p.stat()
            except OSError as exc:
                yield rel, own, exc
                continue
            yield rel, own, _parse_py_file(p, st.st_mtime_ns, st.st_size)


def find_cross_package_exports(root: Path = ROOT) -> list[CrossPackageExport]:
    """Find cross-package public re-exports across capability sources."""
    out: list[CrossPackageExport] = []
    for rel, own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module):
            continue
        vals = [
            n.value
            for n in tree.body
            if isinstance(n, (ast.Assign, ast.AnnAssign))
            and n.value is not None
            and any(
                isinstance(t, ast.Name) and t.id == "__all__"
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
            )
        ]
        exp = {
            e.value
            for v in vals
            if isinstance(v, (ast.List, ast.Tuple))
            for e in v.elts
            if isinstance(e, ast.Constant) and isinstance(e.value, str)
        }
        shim = all(
            isinstance(n, (ast.Import, ast.ImportFrom))
            or getattr(n, "value", None) in vals
            or (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
            for n in tree.body
        )
        strict = rel.startswith(_STRICT)
        for n in tree.body:
            if not (isinstance(n, ast.ImportFrom) and n.level == 0 and n.module):
                continue
            top = n.module.split(".")[0]
            if top.startswith("ditto_") and (src := top[6:]) != own:
                out.extend(
                    CrossPackageExport(rel, nm, n.module, own, src)
                    for a in n.names
                    if a.name != "*"
                    and not (nm := a.asname or a.name).startswith("_")
                    and (nm in exp or shim or strict)
                )
    return sorted(out)


def _forbidden_kernel_calls(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in _KERNEL_FORBIDDEN_CALLS:
            found.add(func.id)
        elif (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in {"builtins", "__builtins__"}
            and func.attr in _KERNEL_FORBIDDEN_CALLS
        ):
            found.add(func.attr)
    return found


def _collect_imported_modules(tree: ast.Module) -> set[str]:
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods.add(node.module.split(".")[0])
    return mods


def _is_type_checking_guard(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _is_forbidden_loguru_stmt(node: ast.AST, *, in_type_checking: bool) -> bool:
    if isinstance(node, ast.Import):
        return any(a.name.split(".")[0] == "loguru" for a in node.names)
    if (
        isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module
        and node.module.split(".")[0] == "loguru"
    ):
        return not in_type_checking or any(
            a.name in {"logger", "*"} for a in node.names
        )
    return False


def _has_runtime_loguru_import(tree: ast.Module) -> bool:
    """Return True if module imports loguru outside TYPE_CHECKING-only type stubs."""

    def _visit(node: ast.AST, *, in_type_checking: bool) -> bool:
        if _is_forbidden_loguru_stmt(node, in_type_checking=in_type_checking):
            return True
        if isinstance(node, ast.If):
            is_tc = in_type_checking or _is_type_checking_guard(node.test)
            return any(_visit(stmt, in_type_checking=is_tc) for stmt in node.body) or (
                any(
                    _visit(stmt, in_type_checking=in_type_checking)
                    for stmt in node.orelse
                )
            )
        return any(
            _visit(child, in_type_checking=in_type_checking)
            for child in ast.iter_child_nodes(node)
        )

    return _visit(tree, in_type_checking=False)


def _check_module_imports(rel: str, own: str, mods: set[str]) -> list[str]:
    errs: list[str] = []
    for mod in sorted(mods):
        if own == "kernel" and mod not in _KERNEL_ALLOWED_IMPORTS:
            errs.append(
                f"{rel}: ditto_kernel must not import {mod!r} "
                "(outside pure-stdlib allowlist)"
            )
        if mod == "cvxpy" and own != "portfolio":
            errs.append(f"{rel}: cvxpy only allowed in ditto_portfolio (in {own})")
        if mod == "scipy" and own not in {"portfolio", "analysis"}:
            errs.append(
                f"{rel}: scipy only allowed in ditto_portfolio/ditto_analysis "
                f"(in {own})"
            )
        if mod == "opentelemetry":
            errs.append(
                f"{rel}: opentelemetry is retired (local-223); "
                "use ditto_platform.foundation.logger instead"
            )
        if mod == "orjson":
            errs.append(
                f"{rel}: orjson is retired (local-225); "
                "use pydantic_core.to_json (HTTP responses) or "
                "ditto_platform.foundation.json_dumps/json_loads / stdlib json instead"
            )
        if mod == "jinja2":
            errs.append(
                f"{rel}: jinja2 is retired (local-228); "
                "use AlertManager.send_direct instead of Jinja2 templates"
            )
        if mod == "logging" and rel not in _STDLIB_LOGGING_ALLOWED:
            errs.append(
                f"{rel}: stdlib logging is forbidden in business modules "
                "(use ditto_platform.foundation.logger)"
            )
    return errs


def _is_allowed_route_observability_module(mod: str) -> bool:
    return mod == "ditto_platform.foundation.observability" or mod.startswith(
        "ditto_platform.foundation.observability."
    )


def _route_platform_import_violations(rel: str, node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            is_plat = alias.name == "ditto_platform" or alias.name.startswith(
                "ditto_platform."
            )
            if is_plat and not _is_allowed_route_observability_module(alias.name):
                yield (
                    f"{rel}:{node.lineno}: ditto_apps.api.routes must not "
                    f"import platform/storage module {alias.name!r} "
                    "(route through ditto_application)"
                )
    elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        mod = node.module
        if (
            mod != "ditto_platform" and not mod.startswith("ditto_platform.")
        ) or _is_allowed_route_observability_module(mod):
            return
        if mod == "ditto_platform.foundation":
            for alias in node.names:
                if alias.name not in _ALLOWED_ROUTE_PLATFORM_OBSERVABILITY_SYMBOLS:
                    yield (
                        f"{rel}:{node.lineno}: ditto_apps.api.routes must not "
                        "import physical storage/platform symbol "
                        f"{f'{mod}.{alias.name}'!r} (route through ditto_application)"
                    )
            return
        yield (
            f"{rel}:{node.lineno}: ditto_apps.api.routes must not "
            f"import physical storage/platform module {mod!r} "
            "(route through ditto_application)"
        )


def _check_route_and_backtest_isolation(
    rel: str, own: str, tree: ast.Module, mods: set[str]
) -> list[str]:
    errs: list[str] = []
    if own == "backtest" and "ditto_data" in mods:
        errs.append(
            f"{rel}: ditto_backtest must not import ditto_data "
            "(use consumer-owned BacktestMarketPort)"
        )
    if not rel.startswith(_API_ROUTES_PREFIX):
        return errs
    if "ditto_data" in mods:
        errs.append(
            f"{rel}: ditto_apps.api.routes must not import ditto_data "
            "(route through ditto_application)"
        )
    for node in ast.walk(tree):
        errs.extend(_route_platform_import_violations(rel, node))
    return errs


def check_dependency_isolation(root: Path = ROOT) -> list[str]:
    """Enforce ditto_kernel zero-I/O allowlist and cvxpy/scipy/logging isolation."""
    errs: list[str] = []
    for rel, own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module):
            errs.append(f"{rel}: unparseable Python source ({tree})")
            continue
        mods = _collect_imported_modules(tree)
        errs.extend(_check_module_imports(rel, own, mods))
        errs.extend(_check_route_and_backtest_isolation(rel, own, tree, mods))
        if (
            rel != _LOGURU_FACADE_PATH
            and rel not in _DIRECT_LOGURU_ALLOWED
            and _has_runtime_loguru_import(tree)
        ):
            errs.append(
                f"{rel}: direct loguru import is forbidden "
                "(use ditto_platform.foundation.logger)"
            )
        if own == "kernel":
            errs.extend(
                f"{rel}: ditto_kernel must not call builtin {name!r}"
                for name in sorted(_forbidden_kernel_calls(tree))
            )
    return errs


def check_cross_package_exports(root: Path = ROOT) -> list[str]:
    """Format cross-package public re-export violations."""
    return [
        f"{e.path}: re-exports {e.exported_name!r} from {e.imported_from}"
        f" ({e.source_package} -> {e.owner_package})"
        for e in find_cross_package_exports(root)
    ]


def check_exception_hierarchy(root: Path = ROOT) -> list[str]:
    """Fail if any custom exception inherits from stdlib instead of DittoError."""
    errs: list[str] = []
    for rel, _own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef) or node.name == "DittoError":
                continue
            bases = [ast.unparse(b) for b in node.bases]
            if any(b in _STDLIB_EXCEPTION_BASES for b in bases):
                key = f"{rel}:{node.name}"
                if key not in _LEGACY_NON_DITTO_EXCEPTIONS:
                    errs.append(
                        f"{key}: exception inherits from {bases} instead of DittoError"
                    )
    return sorted(errs)


def check_versioned_module_names(root: Path = ROOT) -> list[str]:
    """Fail if any new *_v2* or *_v3* module is added outside legacy baseline."""
    errs: list[str] = []
    for rel, _own, _tree in _src_trees(root):
        stem = Path(rel).stem
        if _VERSIONED_STEM_RE.search(stem) and rel not in _LEGACY_VERSIONED_MODULES:
            errs.append(f"{rel}: new versioned module (*_v2*/*_v3*) is forbidden")
    return sorted(errs)


def check_route_error_reraisers(root: Path = ROOT) -> list[str]:
    """Fail if HTTP route modules define local _raise_* or use raise_business_error."""
    errs: list[str] = []
    for rel, _own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module):
            continue
        if not (
            rel.startswith("apps/backend/src/ditto_apps/api/routes/")
            or rel == "apps/backend/src/ditto_apps/api/mutation_idempotency.py"
        ):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                node.name.startswith(("_raise_", "raise_"))
            ):
                errs.append(
                    f"{rel}:{node.lineno}: local route error translation helper "
                    f"{node.name!r} is forbidden (use AppErrorCategory + ASGI "
                    "app_error_handler)"
                )
            elif (
                rel not in _LEGACY_BUSINESS_ERROR_ROUTES
                and isinstance(node, ast.ImportFrom)
                and any(alias.name == "raise_business_error" for alias in node.names)
            ):
                errs.append(
                    f"{rel}:{node.lineno}: raise_business_error is retired outside "
                    "legacy v1 backtest routes (use AppErrorCategory + ASGI "
                    "app_error_handler)"
                )
    return sorted(errs)


def check_vague_helper_modules(root: Path = ROOT) -> list[str]:
    """Fail if any new helpers/utils/common module is added outside ratchet baseline."""
    errs: list[str] = []
    for rel, _own, _tree in _src_trees(root):
        path_obj = Path(rel)
        tokens = (*path_obj.parts[:-1], path_obj.stem)
        if (
            any(tok in _VAGUE_NAMESPACE_TOKENS for tok in tokens)
            and rel not in _LEGACY_VAGUE_HELPER_MODULES
        ):
            errs.append(
                f"{rel}: new vague namespace module (helpers/utils/common) "
                "is forbidden; promote to an explicit domain module"
            )
    return sorted(errs)


def check_sprint_codename_modules(root: Path = ROOT) -> list[str]:
    """Fail if any production or script Python file uses a sprint codename stem."""
    errs: list[str] = []
    rel_paths = [rel for rel, _own, _tree in _src_trees(root)]
    scripts_dir = root / "scripts"
    if scripts_dir.is_dir():
        rel_paths.extend(
            p.relative_to(root).as_posix()
            for p in sorted(scripts_dir.rglob("*.py"))
            if "__pycache__" not in p.parts
        )
    for rel in rel_paths:
        path_obj = Path(rel)
        segments = (*path_obj.parts[:-1], path_obj.stem)
        if any(_SPRINT_CODENAME_STEM_RE.search(seg) for seg in segments):
            errs.append(
                f"{rel}: sprint/batch codename module stem is forbidden; "
                "name modules by durable domain responsibility"
            )
    return sorted(errs)


def _ts_code_err(rel: str, lineno: int, kind: str) -> str:
    return (
        f"{rel}:{lineno}: {kind} 'ts_code' is forbidden outside "
        f"{_TUSHARE_ADAPTER_PREFIX} (use 'ticker')"
    )


def _class_ts_code_violations(rel: str, node: ast.ClassDef) -> Iterator[str]:
    for stmt in node.body:
        if (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id == "ts_code"
        ):
            yield _ts_code_err(rel, stmt.lineno, "class attribute")
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "ts_code":
                    yield _ts_code_err(rel, stmt.lineno, "class attribute")
        elif (
            isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            and stmt.name == "ts_code"
        ):
            yield _ts_code_err(rel, stmt.lineno, "method/property")


def _func_ts_code_violations(
    rel: str, node: ast.FunctionDef | ast.AsyncFunctionDef
) -> Iterator[str]:
    all_args = (
        *node.args.posonlyargs,
        *node.args.args,
        *node.args.kwonlyargs,
        node.args.vararg,
        node.args.kwarg,
    )
    for arg in all_args:
        if arg is not None and arg.arg == "ts_code":
            yield _ts_code_err(rel, arg.lineno, "parameter")


_ATTR_LOOKUP_MIN_ARGS: Final[int] = 2


def _call_ts_code_violations(rel: str, node: ast.Call) -> Iterator[str]:
    for kw in node.keywords:
        if kw.arg == "ts_code":
            yield _ts_code_err(rel, kw.lineno, "call keyword")
    if (
        isinstance(node.func, ast.Name)
        and node.func.id in {"getattr", "hasattr", "setattr"}
        and len(node.args) >= _ATTR_LOOKUP_MIN_ARGS
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "ts_code"
    ):
        yield _ts_code_err(rel, node.args[1].lineno, f"{node.func.id} attribute")


def check_vendor_ts_code_isolation(root: Path = ROOT) -> list[str]:
    """Forbid vendor `ts_code` fields, params, kwargs, or dict keys outside Tushare."""
    errs: list[str] = []
    for rel, _own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module) or rel.startswith(_TUSHARE_ADAPTER_PREFIX):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                errs.extend(_class_ts_code_violations(rel, node))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                errs.extend(_func_ts_code_violations(rel, node))
            elif isinstance(node, ast.Dict):
                errs.extend(
                    _ts_code_err(rel, key.lineno, "dict literal key")
                    for key in node.keys
                    if isinstance(key, ast.Constant) and key.value == "ts_code"
                )
            elif isinstance(node, ast.Call):
                errs.extend(_call_ts_code_violations(rel, node))
            elif (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Store)
                and node.attr == "ts_code"
            ):
                errs.extend([_ts_code_err(rel, node.lineno, "attribute assignment")])
    return sorted(errs)


def main() -> int:
    """CLI entrypoint for dependency, re-export, and G0 ratchet hygiene."""
    errs = [
        *check_dependency_isolation(ROOT),
        *check_cross_package_exports(ROOT),
        *check_exception_hierarchy(ROOT),
        *check_versioned_module_names(ROOT),
        *check_sprint_codename_modules(ROOT),
        *check_vendor_ts_code_isolation(ROOT),
        *check_route_error_reraisers(ROOT),
        *check_vague_helper_modules(ROOT),
    ]
    print(
        "\n".join(errs) or "Package hygiene passed.",
        file=sys.stderr if errs else sys.stdout,
    )
    return int(bool(errs))


if __name__ == "__main__":
    raise SystemExit(main())
