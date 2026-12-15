"""Unified native Rust tach impact graph + package closure from tach.toml."""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from tach import extension as tach_ext

SCAN_ROOTS = ("packages", "apps/backend", "tooling", "scripts", "tests")
_EXCLUDES_S = (
    "**/__pycache__/**,.venv/**,build/**,dist/**,node_modules/**,.git/**,.cache/**,"
    "data/**,state/**,apps/web/**,docs/**,artifacts/**,contracts/**,config/**,"
    "deploy/**,logs/**,test-results/**,.pytest_cache/**,.ruff_cache/**,.hypothesis/**"
)
_DYNAMIC_CALLS = frozenset({"import_module", "__import__"})
_OPAQUE_PATH_CALLS = frozenset({"spec_from_file_location", "run_path"})
_PY_INTERPRETERS = frozenset({"python", "python3", "pytest", "uv"})
_SENT_S = (
    "import_module,__import__,spec_from_file_location,run_path,"
    "subprocess,Popen,sys.executable,.glob(,.rglob("
)
_SENTINELS = tuple(s.encode() for s in _SENT_S.split(","))
_SRC_MIN_PARTS, _OWNER_MIN_PARTS = 4, 2


class WorkspaceGraph(NamedTuple):
    owners: frozenset[str]
    dependents: dict[str, frozenset[str]]
    incomplete: bool = False

    def production_closure(self, changed_owners: Iterable[str]) -> set[str]:
        reached = {o for o in changed_owners if o in self.owners}
        frontier = list(reached)
        while frontier:
            for dep in self.dependents.get(frontier.pop(), ()):
                if dep not in reached:
                    reached.add(dep)
                    frontier.append(dep)
        return reached


class ModuleGraph(NamedTuple):
    root: Path
    tach_map: tach_ext.DependentMap
    files: frozenset[str]
    tests_by_dir: dict[str, tuple[str, ...]]
    conftests: frozenset[str]
    always_selected: frozenset[str]
    opaque_modules: frozenset[str]
    pit_tests: frozenset[str]
    workspace: WorkspaceGraph
    incomplete: bool = False


class AffectedSelection(NamedTuple):
    selected: tuple[str, ...]
    pit_selected: tuple[str, ...]
    tooling_selected: tuple[str, ...]
    widened_trees: tuple[str, ...]
    incomplete: bool = False
    reason: str = ""


def is_test_path(path: str) -> bool:
    name = Path(path).name
    in_t = "/tests/" in path or path.startswith("tests/")
    return (
        path.endswith(".py")
        and in_t
        and (name.startswith("test_") or name.endswith("_test.py"))
    )


def is_production_source(path: str) -> bool:
    if not path.endswith(".py") or "/tests/" in path or path.startswith("tests/"):
        return False
    p = Path(path).parts
    return len(p) >= _SRC_MIN_PARTS and (
        (p[0] == "packages" and p[2] == "src") or p[:3] == ("apps", "backend", "src")
    )


def diff_paths(root: Path, base: str, head: str) -> list[str]:
    cmd = ["git", "diff", "--name-only", "--no-renames", base, head]
    return [
        ln
        for ln in subprocess.check_output(cmd, cwd=root, text=True).splitlines()
        if ln
    ]


def _owner(val: str, *, is_mod: bool = False) -> str | None:
    if is_mod:
        top = val.split(".", 1)[0]
        if top == "ditto_apps":
            return "apps/backend"
        return f"packages/{top[6:]}" if top.startswith("ditto_") else None
    p = Path(val).parts
    if len(p) >= _OWNER_MIN_PARTS and p[0] == "packages":
        return f"packages/{p[1]}"
    return "apps/backend" if p[:2] == ("apps", "backend") else None


def load_workspace_graph(root: Path) -> WorkspaceGraph:
    try:
        cfg = tomllib.loads((root / "tach.toml").read_text("utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return WorkspaceGraph(frozenset(), {}, incomplete=True)
    owners: set[str] = set()
    rev: dict[str, set[str]] = {}
    for mod in cfg.get("modules", ()):
        if not isinstance(mod, dict):
            continue
        if not (src := _owner(str(mod.get("path", "")), is_mod=True)):
            continue
        owners.add(src)
        for dep in mod.get("depends_on") or ():
            dp = str(dep["path"]) if isinstance(dep, dict) else str(dep)
            if (dst := _owner(dp, is_mod=True)) and dst != src:
                owners.add(dst)
                rev.setdefault(dst, set()).add(src)
    return WorkspaceGraph(
        frozenset(owners),
        {k: frozenset(v) for k, v in rev.items()},
        incomplete=not owners,
    )


def _is_src_py_glob(node: ast.Call, name: str) -> bool:
    a0 = node.args[0] if node.args else None
    v = a0.value if isinstance(a0, ast.Constant) and isinstance(a0.value, str) else ""
    return name in {"glob", "rglob"} and "src/" in v and v.endswith(".py")


def _is_opaque(tree: ast.AST, *, is_test: bool) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
            if name in _OPAQUE_PATH_CALLS or (is_test and _is_src_py_glob(node, name)):
                return True
            if name in _DYNAMIC_CALLS:
                a0 = node.args[0] if node.args else None
                ok_lit = (
                    isinstance(a0, ast.Constant)
                    and isinstance(a0.value, str)
                    and bool(a0.value)
                    and not a0.value.startswith(".")
                )
                if not ok_lit:
                    return True
        elif is_test and isinstance(node, (ast.List, ast.Tuple)):
            for el in node.elts:
                is_s = (
                    isinstance(el, ast.Constant)
                    and isinstance(el.value, str)
                    and Path(el.value).name in _PY_INTERPRETERS
                )
                is_e = (
                    isinstance(el, ast.Attribute)
                    and el.attr == "executable"
                    and isinstance(el.value, ast.Name)
                    and el.value.id == "sys"
                )
                if is_s or is_e:
                    return True
    return False


def _has_pit_mark(tree: ast.AST) -> bool:
    """Return True if ``tree`` uses ``pytest.mark.pit`` or dynamic hooks."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "pit":
            return True
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "pytest_collection_modifyitems"
        ):
            return True
    return False


def _scan(root: Path):
    files, cfs, always, opaque, pit = (set() for _ in range(5))
    tbd, inc = {}, False
    cands = [root / "conftest.py"] if (root / "conftest.py").is_file() else []
    for sr in SCAN_ROOTS:
        if (base := root / sr).is_dir():
            cands.extend(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)
    for path in sorted(cands):
        rel = path.relative_to(root).as_posix()
        files.add(rel)
        try:
            raw = path.read_bytes()
            tree = ast.parse(raw)
        except (OSError, SyntaxError):
            inc = True
            continue
        is_t = is_test_path(rel)
        if is_t:
            if (
                b"pit" in raw or b"pytest_collection_modifyitems" in raw
            ) and _has_pit_mark(tree):
                pit.add(rel)
            par = Path(rel).parent
            for d in (par, *par.parents):
                tbd.setdefault(d.as_posix(), []).append(rel)
        if path.name == "conftest.py":
            cfs.add(rel)
        if any(tok in raw for tok in _SENTINELS) and _is_opaque(tree, is_test=is_t):
            (always if is_t else opaque).add(rel)
    return files, tbd, cfs, always, opaque, pit, inc


def _build_tach_map(
    root: Path, conftests: Iterable[str]
) -> tach_ext.DependentMap | None:
    roots: list[Path] = []
    if (tt := root / "tach.toml").is_file():
        try:
            raw_sr = tomllib.loads(tt.read_text("utf-8")).get("source_roots") or ()
            roots = [Path(str(sr)) for sr in raw_sr if (root / str(sr)).is_dir()]
        except (OSError, tomllib.TOMLDecodeError):
            return None
    roots.append(Path())
    seen = set(roots)
    for cf in sorted(conftests):
        if (par := Path(cf).parent) not in seen and (root / par).is_dir():
            seen.add(par)
            roots.append(par)
    cfg = tach_ext.ProjectConfig()
    cfg.source_roots = roots
    cfg.ignore_type_checking_imports, cfg.include_string_imports = False, True
    cfg.exclude = list(map(str, _EXCLUDES_S.split(",")))
    dmap = tach_ext.DependentMap(root, cfg, tach_ext.Direction.Dependents)
    dmap.rebuild()
    return dmap


def load_module_graph(root: Path) -> ModuleGraph:
    resolved = root.resolve()
    ws = load_workspace_graph(resolved)
    files, tbd, cfs, always, opaque, pit, inc = _scan(resolved)
    dmap = _build_tach_map(resolved, cfs)
    if dmap is None:
        cfg = tach_ext.ProjectConfig()
        dmap = tach_ext.DependentMap(resolved, cfg, tach_ext.Direction.Dependents)
        inc = True
    tmap = {k: tuple(sorted(v)) for k, v in tbd.items()}
    fs = (frozenset(files), tmap, frozenset(cfs), frozenset(always))
    return ModuleGraph(
        resolved, dmap, *fs, frozenset(opaque), frozenset(pit), ws, inc or ws.incomplete
    )


def _closure(
    graph: ModuleGraph, qfiles: list[Path], fb_owners: set[str]
) -> tuple[set[str], str]:
    if not qfiles:
        return set(), ""
    try:
        return {p.replace("\\", "/") for p in graph.tach_map.get_closure(qfiles)}, ""
    except ValueError:
        reached: set[str] = set()
        for q in qfiles:
            try:
                reached.update(
                    p.replace("\\", "/") for p in graph.tach_map.get_closure([q])
                )
            except ValueError:
                qs = q.as_posix()
                if is_test_path(qs) or q.name == "conftest.py":
                    continue
                if own := _owner(qs):
                    fb_owners.add(own)
                else:
                    return set(), f"unmapped python file: {qs}"
        return reached, ""


def _seed(
    graph: ModuleGraph, changed: Sequence[str]
) -> tuple[list[Path], set[str], set[str], str]:
    qfiles, selected, fb_owners = [], set(), set()
    for p in changed:
        if p in graph.files:
            qfiles.append(Path(p))
            if is_test_path(p):
                selected.add(p)
            if Path(p).name == "conftest.py":
                selected.update(graph.tests_by_dir.get(Path(p).parent.as_posix(), ()))
        elif own := _owner(p):
            fb_owners.add(own)
        elif not p.endswith((".md", ".rst")):
            return [], set(), set(), f"unowned changed path: {p}"
    return qfiles, selected, fb_owners, ""


def select_affected_tests(
    graph: ModuleGraph, changed: Sequence[str]
) -> AffectedSelection:
    if graph.incomplete:
        return AffectedSelection((), (), (), (), True, "module graph incomplete")
    qfiles, selected, fb_owners, err = _seed(graph, changed)
    if err:
        return AffectedSelection((), (), (), (), True, err)
    reached, c_err = _closure(graph, qfiles, fb_owners)
    if c_err:
        return AffectedSelection((), (), (), (), True, c_err)
    if any(p in graph.opaque_modules for p in reached | {q.as_posix() for q in qfiles}):
        return AffectedSelection((), (), (), (), True, "dynamic import in prod closure")
    for p in reached:
        if is_test_path(p):
            selected.add(p)
        if p in graph.conftests:
            selected.update(graph.tests_by_dir.get(Path(p).parent.as_posix(), ()))
    ws_owns = graph.workspace.production_closure(fb_owners) if fb_owners else ()
    widened = sorted(
        td for o in ws_owns if (graph.root / (td := f"{o}/tests")).is_dir()
    )
    for td in widened:
        selected.update(graph.tests_by_dir.get(td, ()))
    if any(not is_test_path(p) for p in changed):
        has_tool = any(p.startswith(("tooling/", "scripts/")) for p in changed)
        selected.update(
            p for p in graph.always_selected if has_tool or not p.startswith("tooling/")
        )
    ordered = tuple(sorted(p for p in selected if not p.startswith("tests/")))
    tooling = tuple(p for p in ordered if p.startswith("tooling/"))
    non_t = tuple(p for p in ordered if not p.startswith("tooling/"))
    pit_sel = tuple(p for p in non_t if p in graph.pit_tests)
    return AffectedSelection(non_t, pit_sel, tooling, tuple(widened))


def plan_backend_scope(root: Path, changed: Sequence[str]) -> tuple[list[str], bool]:
    ws = load_workspace_graph(root)
    if ws.incomplete:
        return [], True
    owners: set[str] = set()
    for p in changed:
        if p.endswith((".md", ".rst")):
            continue
        if (own := _owner(p)) is None:
            return [], True
        owners.add(own)
    dirs = sorted(
        td
        for o in ws.production_closure(owners)
        if (root / (td := f"{o}/tests")).is_dir()
    )
    return dirs, not dirs


def main(argv: list[str] | None = None) -> int:
    """Print impact-scope report for a git base..head range."""
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    rep = sub.add_parser("report", help="report affected backend scope for base..head")
    rep.add_argument("--base", required=True)
    rep.add_argument("--head", required=True)
    a = p.parse_args(argv)
    try:
        top = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"], text=True
        )
        root = Path(top.strip()).resolve()
        paths = diff_paths(root, a.base, a.head)
        dirs, esc = plan_backend_scope(root, paths)
    except subprocess.CalledProcessError as err:
        print(f"impact-scope: {err}", file=sys.stderr)
        return 1
    print(f"changed_paths: {len(paths)}\ntest_dirs: {dirs}\nescalation: {esc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
