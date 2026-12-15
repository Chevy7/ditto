"""Single-package dependency isolation and cross-package re-export guards."""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Final, NamedTuple

ROOT = Path(__file__).resolve().parents[2]
_STD = frozenset(sys.stdlib_module_names) | frozenset(sys.builtin_module_names)
_KERNEL_FORBIDDEN_STDLIB: Final = frozenset(
    {"os", "pathlib", "sqlite3", "socket", "subprocess", "urllib", "http"}
)
_STRICT = (
    "packages/execution/src/ditto_execution/reality/",
    "packages/features/src/ditto_features/models/",
)


class CrossPackageExport(NamedTuple):
    """Cross-package public re-export violation record."""

    path: str
    exported_name: str
    imported_from: str
    owner_package: str
    source_package: str


def _src_trees(root: Path) -> Iterator[tuple[str, str, ast.Module | Exception]]:
    dirs = [*(root / "packages").glob("*/src"), root / "apps/backend/src"]
    for src in sorted(d for d in dirs if d.is_dir()):
        own = "apps" if src.parent.name == "backend" else src.parent.name
        for p in sorted(src.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(root).as_posix()
            try:
                yield rel, own, ast.parse(p.read_text("utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError) as exc:
                yield rel, own, exc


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


def check_dependency_isolation(root: Path = ROOT) -> list[str]:
    """Enforce ditto_kernel zero-I/O stdlib-only and cvxpy portfolio-only imports."""
    errs: list[str] = []
    ok_k = (_STD - _KERNEL_FORBIDDEN_STDLIB) | {"__future__", "ditto_kernel"}
    for rel, own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module):
            errs.append(f"{rel}: unparseable Python source ({tree})")
            continue
        mods: set[str] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                mods.update(a.name.split(".")[0] for a in n.names)
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                mods.add(n.module.split(".")[0])
        for m in sorted(mods):
            if own == "kernel" and m not in ok_k:
                if m in _KERNEL_FORBIDDEN_STDLIB:
                    errs.append(
                        f"{rel}: ditto_kernel must not import stdlib I/O module {m!r}"
                    )
                else:
                    errs.append(f"{rel}: ditto_kernel must not import {m!r}")
            if m == "cvxpy" and own != "portfolio":
                errs.append(f"{rel}: cvxpy only allowed in ditto_portfolio (in {own})")
    return errs


def check_cross_package_exports(root: Path = ROOT) -> list[str]:
    """Format cross-package public re-export violations."""
    return [
        f"{e.path}: re-exports {e.exported_name!r} from {e.imported_from}"
        f" ({e.source_package} -> {e.owner_package})"
        for e in find_cross_package_exports(root)
    ]


def main() -> int:
    """CLI entrypoint for single-package dependency and re-export hygiene."""
    errs = [*check_dependency_isolation(ROOT), *check_cross_package_exports(ROOT)]
    print(
        "\n".join(errs) or "Package hygiene passed.",
        file=sys.stderr if errs else sys.stdout,
    )
    return int(bool(errs))


if __name__ == "__main__":
    raise SystemExit(main())
