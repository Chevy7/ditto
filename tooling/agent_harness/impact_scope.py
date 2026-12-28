"""Unified native Rust tach impact graph, content-verified cache, and closure."""

from __future__ import annotations

import argparse
import ast
import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import tach
from tach import extension as tach_ext

from tooling.agent_harness import policy as pm

SCAN_ROOTS = ("packages", "apps/backend", "tooling", "scripts", "tests")
_EXCLUDES_S = (
    "**/__pycache__/**,.venv/**,build/**,dist/**,node_modules/**,.git/**,.cache/**,"
    "data/**,state/**,apps/web/**,docs/**,contracts/**,config/**,"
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
CACHE_REL = ".cache/ditto-agent-harness/impact_graph_cache.json"
_CACHE_SCHEMA_VERSION = 3
_CACHE_BODY_KEYS = frozenset(
    {
        "schema_version",
        "fingerprint",
        "incomplete",
        "dependents",
        "files",
        "tests_by_dir",
        "conftests",
        "always_selected",
        "opaque_modules",
        "pit_tests",
        "source_roots",
    }
)
_SKIP_WALK_DIRS = frozenset(
    {"__pycache__", ".pytest_cache", ".ruff_cache", ".hypothesis", ".venv", ".git"}
)


class CachedDependentMap:
    """Pure-Python reverse-dependency BFS mirror of ``tach_ext.DependentMap``."""

    def __init__(self, dependents: Mapping[str, Sequence[str]]) -> None:
        self.dependents: dict[str, tuple[str, ...]] = {
            k.replace("\\", "/"): tuple(dict.fromkeys(v.replace("\\", "/") for v in vs))
            for k, vs in dependents.items()
        }

    def get_closure(self, paths: Sequence[Path]) -> set[str]:
        seeds: list[str] = []
        for path in paths:
            key = path.as_posix().replace("\\", "/")
            if key not in self.dependents:
                raise ValueError(f"File not found in dependent map: {key!r}")
            seeds.append(key)
        reached = set(seeds)
        frontier = list(seeds)
        while frontier:
            cur = frontier.pop()
            for dep in self.dependents.get(cur, ()):
                if dep not in reached:
                    reached.add(dep)
                    frontier.append(dep)
        return reached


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
    tach_map: tach_ext.DependentMap | CachedDependentMap
    files: frozenset[str]
    tests_by_dir: dict[str, tuple[str, ...]]
    conftests: frozenset[str]
    always_selected: frozenset[str]
    opaque_modules: frozenset[str]
    pit_tests: frozenset[str]
    workspace: WorkspaceGraph
    incomplete: bool = False
    source_roots: tuple[str, ...] = ()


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


def diff_paths(
    root: Path, base: str, head: str, *, include_deleted: bool = True
) -> list[str]:
    for ref in (base, head):
        if not ref.strip() or ref.strip().startswith("-"):
            raise ValueError(f"invalid git ref for diff_paths: {ref!r}")
    # Line-oriented diff output quotes non-ASCII and control characters.
    cmd = ["git", "diff", "--name-only", "-z", "--no-renames"]
    if not include_deleted:
        cmd.append("--diff-filter=d")
    cmd.extend(["--end-of-options", base, head, "--"])
    raw = subprocess.check_output(cmd, cwd=root, timeout=30)
    return [os.fsdecode(path) for path in raw.split(b"\0") if path]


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


def _collect_py_candidates(root: Path) -> list[Path]:
    cands: list[Path] = []
    root_cf = root / "conftest.py"
    if root_cf.is_file() or root_cf.is_symlink():
        cands.append(root_cf)
    for sr in SCAN_ROOTS:
        base = root / sr
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_WALK_DIRS)
            cur = Path(dirpath)
            for fname in sorted(filenames):
                if fname.endswith(".py"):
                    cands.append(cur / fname)
    return sorted(cands, key=lambda p: p.relative_to(root).as_posix())


def _hash_config_file(hasher: Any, label: str, path: Path) -> None:
    hasher.update(label.encode("utf-8") + b"\0")
    if path.is_symlink():
        hasher.update(b"L\0" + str(path.readlink()).encode("utf-8") + b"\0")
    if path.is_file():
        hasher.update(b"F\0" + path.read_bytes() + b"\0")
    else:
        hasher.update(b"M\0")


def compute_graph_fingerprint(
    root: Path, candidates: Sequence[Path] | None = None
) -> str | None:
    """Hash every managed/untracked .py path, file mode, full bytes, and configs."""
    cands = list(candidates) if candidates is not None else _collect_py_candidates(root)
    hasher = hashlib.sha256()
    header = (
        f"v={_CACHE_SCHEMA_VERSION}|tach={getattr(tach, '__version__', 'unknown')}|"
        f"py={sys.version_info.major}.{sys.version_info.minor}|"
        f"excl={_EXCLUDES_S}|sent={_SENT_S}"
    )
    hasher.update(header.encode("utf-8") + b"\0")
    try:
        _hash_config_file(hasher, "tach.toml", root / "tach.toml")
        _hash_config_file(hasher, "pyproject.toml", root / "pyproject.toml")
        for path in cands:
            rel = path.relative_to(root).as_posix()
            hasher.update(rel.encode("utf-8") + b"\0")
            st = path.lstat()
            mode_bits = f"{stat.S_IFMT(st.st_mode):o}:{stat.S_IMODE(st.st_mode):o}"
            hasher.update(mode_bits.encode("ascii") + b"\0")
            if stat.S_ISLNK(st.st_mode):
                hasher.update(b"L\0" + str(path.readlink()).encode("utf-8") + b"\0")
            hasher.update(path.read_bytes() + b"\0")
    except OSError:
        return None
    return hasher.hexdigest()


def _build_tests_by_dir(files: Iterable[str]) -> dict[str, tuple[str, ...]]:
    tbd: dict[str, list[str]] = {}
    for rel in sorted(files):
        if not is_test_path(rel):
            continue
        par = Path(rel).parent
        for d in (par, *par.parents):
            tbd.setdefault(d.as_posix(), []).append(rel)
    return {k: tuple(v) for k, v in tbd.items()}


def _scan(root: Path, cands: Sequence[Path]):
    files, cfs, always, opaque, pit = (set() for _ in range(5))
    inc = False
    for path in cands:
        rel = path.relative_to(root).as_posix()
        files.add(rel)
        try:
            raw = path.read_bytes()
            tree = ast.parse(raw)
        except (OSError, SyntaxError):
            inc = True
            continue
        is_t = is_test_path(rel)
        if (
            is_t
            and (b"pit" in raw or b"pytest_collection_modifyitems" in raw)
            and _has_pit_mark(tree)
        ):
            pit.add(rel)
        if path.name == "conftest.py":
            cfs.add(rel)
        if any(tok in raw for tok in _SENTINELS) and _is_opaque(tree, is_test=is_t):
            (always if is_t else opaque).add(rel)
    return files, _build_tests_by_dir(files), cfs, always, opaque, pit, inc


def _configured_source_roots(root: Path) -> tuple[list[Path], tuple[str, ...]] | None:
    roots: list[Path] = []
    declared: list[str] = []
    if (tt := root / "tach.toml").is_file():
        try:
            raw_sr = tomllib.loads(tt.read_text("utf-8")).get("source_roots") or ()
            for sr in raw_sr:
                sr_s = str(sr).replace("\\", "/").strip("/")
                declared.append(sr_s)
                if (root / sr_s).is_dir():
                    roots.append(Path(sr_s))
        except (OSError, tomllib.TOMLDecodeError):
            return None
    return roots, tuple(sorted(set(declared)))


def _safe_lstat_id(path: Path) -> tuple[int, int] | None:
    try:
        st = path.lstat()
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _build_casefold_index(
    canonical_files: frozenset[str],
) -> dict[str, tuple[str, ...]]:
    buckets: dict[str, list[str]] = {}
    for rel in sorted(canonical_files):
        buckets.setdefault(rel.casefold(), []).append(rel)
    return {k: tuple(vs) for k, vs in buckets.items()}


def _resolve_canonical_rel(
    root: Path,
    raw_path: str,
    canonical_files: frozenset[str],
    casefold_index: dict[str, tuple[str, ...]],
) -> str | None:
    norm = raw_path.replace("\\", "/")
    if norm in canonical_files:
        return norm
    if not casefold_index:
        casefold_index.update(_build_casefold_index(canonical_files))
    cands = casefold_index.get(norm.casefold(), ())
    if not cands or (raw_fid := _safe_lstat_id(root / norm)) is None:
        return None
    matches = [c for c in cands if _safe_lstat_id(root / c) == raw_fid]
    return matches[0] if len(matches) == 1 else None


def _case_divergence_parent_init(
    raw_norm: str, canon_key: str, canonical_files: frozenset[str]
) -> str | None:
    if raw_norm == canon_key:
        return None
    raw_parts, canon_parts = raw_norm.split("/"), canon_key.split("/")
    if len(raw_parts) != len(canon_parts):
        return None
    diff_idx = next(
        (
            i
            for i, (rp, cp) in enumerate(zip(raw_parts, canon_parts, strict=True))
            if rp != cp
        ),
        0,
    )
    if diff_idx <= 0:
        return None
    init_rel = "/".join([*canon_parts[:diff_idx], "__init__.py"])
    return init_rel if (init_rel in canonical_files and init_rel != canon_key) else None


def _resolve_dependent_values(
    root: Path,
    raw_vals: Sequence[str],
    canonical_files: frozenset[str],
    casefold_index: dict[str, tuple[str, ...]],
) -> list[str] | None:
    resolved: list[str] = []
    for val in raw_vals:
        cv = _resolve_canonical_rel(root, val, canonical_files, casefold_index)
        if cv is None:
            return None
        resolved.append(cv)
    return resolved


def _canonicalize_tach_dependents(
    root: Path,
    raw_map: Mapping[str, Any],
    canonical_files: frozenset[str],
) -> dict[str, list[str]] | None:
    """Fold case-insensitive filesystem aliases onto ``files``; fail closed on drift."""
    casefold_index: dict[str, tuple[str, ...]] = {}
    merged: dict[str, dict[str, None]] = {}
    for raw_key, raw_vals in raw_map.items():
        if not (
            isinstance(raw_key, str)
            and isinstance(raw_vals, (list, tuple))
            and all(isinstance(v, str) for v in raw_vals)
        ):
            return None
        raw_norm = raw_key.replace("\\", "/")
        canon_key = _resolve_canonical_rel(
            root, raw_norm, canonical_files, casefold_index
        )
        if canon_key is None:
            return None
        resolved_vals = _resolve_dependent_values(
            root, raw_vals, canonical_files, casefold_index
        )
        if resolved_vals is None:
            return None
        targets = [canon_key]
        if init_rel := _case_divergence_parent_init(
            raw_norm, canon_key, canonical_files
        ):
            targets.append(init_rel)
        for target_key in targets:
            merged.setdefault(target_key, {}).update(dict.fromkeys(resolved_vals))
    return {k: list(vs) for k, vs in merged.items()}


def _build_tach_dependents(
    root: Path, conftests: Iterable[str]
) -> tuple[CachedDependentMap | None, tuple[str, ...]]:
    parsed = _configured_source_roots(root)
    if parsed is None:
        return None, ()
    roots, declared = parsed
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
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        dmap.write_to_file(tmp_path)
        raw_map = json.loads(tmp_path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, declared
    finally:
        tmp_path.unlink(missing_ok=True)
    if not isinstance(raw_map, dict):
        return None, declared
    return CachedDependentMap(raw_map), declared


def _canonical_cache_digest(body: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_str_list(val: object) -> bool:
    return isinstance(val, list) and all(isinstance(x, str) for x in val)


def _is_str_list_dict(val: object) -> bool:
    return isinstance(val, dict) and all(
        isinstance(k, str) and _is_str_list(v) for k, v in val.items()
    )


def _parse_verified_cache_doc(
    root: Path,
    ws: WorkspaceGraph,
    doc: Mapping[str, Any],
    *,
    expected_files: frozenset[str],
    expected_source_roots: tuple[str, ...],
) -> ModuleGraph | None:
    raw_deps, raw_tbd = doc["dependents"], doc["tests_by_dir"]
    list_fields = (
        doc["files"],
        doc["conftests"],
        doc["always_selected"],
        doc["opaque_modules"],
        doc["pit_tests"],
        doc["source_roots"],
    )
    if not (
        _is_str_list_dict(raw_deps)
        and _is_str_list_dict(raw_tbd)
        and all(_is_str_list(fld) for fld in list_fields)
    ):
        return None
    files = frozenset(doc["files"])
    tbd = {k: tuple(v) for k, v in raw_tbd.items()}
    cfs = frozenset(doc["conftests"])
    always = frozenset(doc["always_selected"])
    opaque = frozenset(doc["opaque_modules"])
    pit = frozenset(doc["pit_tests"])
    source_roots = tuple(doc["source_roots"])
    expected_cfs = frozenset(f for f in files if Path(f).name == "conftest.py")
    subsets_valid = (
        files == expected_files
        and source_roots == expected_source_roots
        and cfs == expected_cfs
        and always <= files
        and opaque <= files
        and pit <= files
        and all(is_test_path(p) for p in always | pit)
        and not any(is_test_path(p) for p in opaque)
        and all(k in files and set(vs) <= files for k, vs in raw_deps.items())
        and tbd == _build_tests_by_dir(files)
    )
    if not subsets_valid:
        return None
    return ModuleGraph(
        root,
        CachedDependentMap(raw_deps),
        files,
        tbd,
        cfs,
        always,
        opaque,
        pit,
        ws,
        ws.incomplete,
        source_roots,
    )


def _try_load_cached_graph(
    root: Path,
    fingerprint: str,
    ws: WorkspaceGraph,
    *,
    expected_files: frozenset[str],
    expected_source_roots: tuple[str, ...],
) -> ModuleGraph | None:
    cache_path = root / CACHE_REL
    if not cache_path.is_file():
        return None
    try:
        doc = json.loads(cache_path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    header_ok = (
        isinstance(doc, dict)
        and set(doc) == (_CACHE_BODY_KEYS | {"payload_sha256"})
        and doc.get("schema_version") == _CACHE_SCHEMA_VERSION
        and doc.get("fingerprint") == fingerprint
        and doc.get("incomplete") is False
    )
    if not header_ok:
        return None
    payload_sha = doc.get("payload_sha256")
    body = {k: doc[k] for k in _CACHE_BODY_KEYS}
    if not isinstance(payload_sha, str) or _canonical_cache_digest(body) != payload_sha:
        return None
    return _parse_verified_cache_doc(
        root,
        ws,
        doc,
        expected_files=expected_files,
        expected_source_roots=expected_source_roots,
    )


def _cache_dir_safe_to_write(root: Path) -> bool:
    """Refuse to write cache files inside a git repo unless CACHE_REL is gitignored."""
    if not (root / ".git").exists():
        return True
    try:
        res = subprocess.run(
            ["git", "check-ignore", "-q", "--", CACHE_REL],
            cwd=root,
            env=pm.clean_git_env(),
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    return res.returncode == 0


def _save_cached_graph(root: Path, fingerprint: str, graph: ModuleGraph) -> None:
    if (
        graph.incomplete
        or not isinstance(graph.tach_map, CachedDependentMap)
        or not _cache_dir_safe_to_write(root)
    ):
        return
    cache_path = root / CACHE_REL
    body = {
        "schema_version": _CACHE_SCHEMA_VERSION,
        "fingerprint": fingerprint,
        "incomplete": False,
        "dependents": {
            k: list(v) for k, v in sorted(graph.tach_map.dependents.items())
        },
        "files": sorted(graph.files),
        "tests_by_dir": {k: list(v) for k, v in sorted(graph.tests_by_dir.items())},
        "conftests": sorted(graph.conftests),
        "always_selected": sorted(graph.always_selected),
        "opaque_modules": sorted(graph.opaque_modules),
        "pit_tests": sorted(graph.pit_tests),
        "source_roots": list(graph.source_roots),
    }
    payload = {**body, "payload_sha256": _canonical_cache_digest(body)}
    tmp: Path | None = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(payload, separators=(",", ":"))
        lock_path = cache_path.with_suffix(".lock")
        with lock_path.open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            tmp = cache_path.with_name(
                f"{cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            tmp.write_text(encoded, encoding="utf-8")
            tmp.replace(cache_path)
            tmp = None
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        return


def load_module_graph(root: Path, *, use_cache: bool = True) -> ModuleGraph:
    resolved = root.resolve()
    ws = load_workspace_graph(resolved)
    cands = _collect_py_candidates(resolved)
    expected_files = frozenset(p.relative_to(resolved).as_posix() for p in cands)
    parsed_sr = _configured_source_roots(resolved)
    cache_enabled = use_cache and os.environ.get("DITTO_IMPACT_GRAPH_CACHE", "1") != "0"
    fingerprint = compute_graph_fingerprint(resolved, cands) if cache_enabled else None
    if fingerprint is not None and not ws.incomplete and parsed_sr is not None:
        cached = _try_load_cached_graph(
            resolved,
            fingerprint,
            ws,
            expected_files=expected_files,
            expected_source_roots=parsed_sr[1],
        )
        if cached is not None:
            return cached

    files, tbd, cfs, always, opaque, pit, inc = _scan(resolved, cands)
    canon_files = frozenset(files)
    dep_map, source_roots = _build_tach_dependents(resolved, cfs)
    canon_deps = (
        _canonicalize_tach_dependents(resolved, dep_map.dependents, canon_files)
        if dep_map is not None
        else None
    )
    if canon_deps is None:
        dep_map = CachedDependentMap({})
        inc = True
    else:
        dep_map = CachedDependentMap(canon_deps)
    graph = ModuleGraph(
        resolved,
        dep_map,
        canon_files,
        tbd,
        frozenset(cfs),
        frozenset(always),
        frozenset(opaque),
        frozenset(pit),
        ws,
        inc or ws.incomplete,
        source_roots,
    )
    if (
        fingerprint is not None
        and not graph.incomplete
        and compute_graph_fingerprint(resolved) == fingerprint
    ):
        _save_cached_graph(resolved, fingerprint, graph)
    return graph


def _incomplete_graph(root: Path) -> ModuleGraph:
    return ModuleGraph(
        root,
        CachedDependentMap({}),
        frozenset(),
        {},
        frozenset(),
        frozenset(),
        frozenset(),
        frozenset(),
        WorkspaceGraph(frozenset(), {}, incomplete=True),
        incomplete=True,
    )


def _resolve_ref_roots(
    resolved: Path, ref: str, clean_env: Mapping[str, str]
) -> tuple[str, list[str]] | None:
    cleaned = ref.strip()
    if not cleaned or cleaned.startswith("-"):
        return None
    rev = subprocess.run(
        [
            "git",
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{cleaned}^{{commit}}",
        ],
        cwd=resolved,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    commit_sha = rev.stdout.strip()
    if rev.returncode != 0 or not commit_sha:
        return None
    names = (*SCAN_ROOTS, "conftest.py", "tach.toml")
    try:
        listed = subprocess.run(
            ["git", "ls-tree", "--name-only", commit_sha, "--", *names],
            cwd=resolved,
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    roots = [ln for ln in listed.stdout.splitlines() if ln]
    return (commit_sha, roots) if (listed.returncode == 0 and roots) else None


def load_module_graph_for_ref(root: Path, ref: str) -> ModuleGraph:
    """Build a module graph for a historical git ref (deleted/renamed paths)."""
    resolved = root.resolve()
    clean_env = pm.clean_git_env()
    resolved_ref = _resolve_ref_roots(resolved, ref, clean_env)
    if resolved_ref is None:
        return _incomplete_graph(resolved)
    commit_sha, roots = resolved_ref
    try:
        with tempfile.TemporaryDirectory(prefix="ditto-impact-base-") as td:
            td_path = Path(td)
            archive = td_path / "base.tar"
            tree = td_path / "tree"
            tree.mkdir()
            arch = subprocess.run(
                ["git", "archive", f"--output={archive}", commit_sha, "--", *roots],
                cwd=resolved,
                env=clean_env,
                capture_output=True,
                check=False,
            )
            if arch.returncode != 0:
                return _incomplete_graph(resolved)
            with tarfile.open(archive) as tar:
                tar.extractall(tree, filter="data")
            return load_module_graph(tree, use_cache=False)
    except (OSError, tarfile.TarError):
        return _incomplete_graph(resolved)


def _expand_init_submodules(graph: ModuleGraph, path: str) -> list[Path]:
    """Expand ``pkg/__init__.py`` to itself plus all managed submodules under pkg."""
    if Path(path).name != "__init__.py":
        return [Path(path)]
    pkg_dir = Path(path).parent.as_posix()
    prefix = "" if pkg_dir in {"", "."} else f"{pkg_dir}/"
    submodules = [
        Path(f) for f in sorted(graph.files) if f != path and f.startswith(prefix)
    ]
    return [Path(path), *submodules]


def _is_managed_leaf(graph: ModuleGraph, qs: str) -> bool:
    """Return True if ``qs`` is in configured source_roots or test/conftest trees."""
    if is_test_path(qs) or Path(qs).name == "conftest.py":
        return True
    return any(
        qs.startswith(f"{sr.rstrip('/')}/")
        for sr in graph.source_roots
        if sr not in {"", "."}
    )


def _single_closure_step(
    graph: ModuleGraph, qfiles: list[Path], fb_owners: set[str]
) -> tuple[set[str], str]:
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
                qs = q.as_posix().replace("\\", "/")
                if _is_managed_leaf(graph, qs):
                    reached.add(qs)
                    continue
                if own := _owner(qs):
                    fb_owners.add(own)
                else:
                    return set(), f"unmapped python file: {qs}"
        return reached, ""


def _closure(
    graph: ModuleGraph, qfiles: list[Path], fb_owners: set[str]
) -> tuple[set[str], str]:
    """Compute reverse closure with transitive CPython ``__init__.py`` expansion."""
    if not qfiles:
        return set(), ""
    reached: set[str] = set()
    expanded_inits: set[str] = set()
    frontier = list(dict.fromkeys(qfiles))
    while frontier:
        step_reached, err = _single_closure_step(graph, frontier, fb_owners)
        if err:
            return set(), err
        reached.update(step_reached)
        next_frontier: list[Path] = []
        for item in sorted(step_reached):
            if (
                item in graph.files
                and Path(item).name == "__init__.py"
                and item not in expanded_inits
            ):
                expanded_inits.add(item)
                for sub in _expand_init_submodules(graph, item):
                    sub_s = sub.as_posix().replace("\\", "/")
                    if sub_s not in reached:
                        next_frontier.append(sub)
        frontier = list(dict.fromkeys(next_frontier))
    return reached, ""


def _resolve_deleted_from_base(
    head: ModuleGraph,
    base: ModuleGraph,
    deleted_path: str,
    qfiles: list[Path],
    selected: set[str],
    fb_owners: set[str],
) -> str:
    """Trace a deleted/renamed path through ``base`` graph into surviving head files."""
    if Path(deleted_path).name == "conftest.py" or (
        Path(deleted_path).name == "__init__.py"
        and ("/tests/" in deleted_path or deleted_path.startswith("tests/"))
    ):
        selected.update(head.tests_by_dir.get(Path(deleted_path).parent.as_posix(), ()))
    base_seeds = _expand_init_submodules(base, deleted_path)
    base_fb: set[str] = set()
    base_reached, base_err = _closure(base, base_seeds, base_fb)
    if base_err:
        return base_err
    if base_fb:
        fb_owners.update(base.workspace.production_closure(base_fb) | base_fb)
    base_all = base_reached | {q.as_posix().replace("\\", "/") for q in base_seeds}
    if any(p in base.opaque_modules for p in base_all):
        return "dynamic import in base prod closure"
    for r in base_reached:
        if r == deleted_path:
            continue
        if is_test_path(r) and r in head.files:
            selected.add(r)
        elif r in head.conftests or r in base.conftests:
            selected.update(head.tests_by_dir.get(Path(r).parent.as_posix(), ()))
        elif r in head.files:
            qfiles.append(Path(r))
    return ""


def _seed(
    graph: ModuleGraph,
    changed: Sequence[str],
    *,
    base_graph: ModuleGraph | None = None,
) -> tuple[list[Path], set[str], set[str], str]:
    qfiles: list[Path] = []
    selected: set[str] = set()
    fb_owners: set[str] = set()
    for p in changed:
        if p in graph.files:
            qfiles.extend(_expand_init_submodules(graph, p))
            if is_test_path(p):
                selected.add(p)
            if Path(p).name == "conftest.py" or (
                Path(p).name == "__init__.py"
                and ("/tests/" in p or p.startswith("tests/"))
            ):
                selected.update(graph.tests_by_dir.get(Path(p).parent.as_posix(), ()))
        elif (
            p.endswith(".py")
            and base_graph is not None
            and not base_graph.incomplete
            and p in base_graph.files
        ):
            err = _resolve_deleted_from_base(
                graph, base_graph, p, qfiles, selected, fb_owners
            )
            if err:
                return [], set(), set(), err
        elif own := _owner(p):
            fb_owners.add(own)
        elif not p.endswith((".md", ".rst")):
            return [], set(), set(), f"unowned changed path: {p}"
    dedup_q = list(dict.fromkeys(qfiles))
    return dedup_q, selected, fb_owners, ""


def _widen_fallback_owners(
    graph: ModuleGraph, fb_owners: set[str], selected: set[str]
) -> tuple[tuple[str, ...], str]:
    if not fb_owners:
        return (), ""
    if unreg := sorted(fb_owners - graph.workspace.owners):
        return (), f"unregistered workspace owner: {', '.join(unreg)}"
    ws_owns = graph.workspace.production_closure(fb_owners)
    widened = tuple(
        sorted(td for o in ws_owns if (graph.root / (td := f"{o}/tests")).is_dir())
    )
    for td in widened:
        selected.update(graph.tests_by_dir.get(td, ()))
    return widened, ""


def select_affected_tests(
    graph: ModuleGraph,
    changed: Sequence[str],
    *,
    base_graph: ModuleGraph | None = None,
) -> AffectedSelection:
    if graph.incomplete:
        return AffectedSelection((), (), (), (), True, "module graph incomplete")
    qfiles, selected, fb_owners, err = _seed(graph, changed, base_graph=base_graph)
    if err:
        return AffectedSelection((), (), (), (), True, err)
    reached, c_err = _closure(graph, qfiles, fb_owners)
    if c_err:
        return AffectedSelection((), (), (), (), True, c_err)
    if any(
        p in graph.opaque_modules
        for p in reached | {q.as_posix().replace("\\", "/") for q in qfiles}
    ):
        return AffectedSelection((), (), (), (), True, "dynamic import in prod closure")
    for p in reached:
        if is_test_path(p):
            selected.add(p)
        if p in graph.conftests:
            selected.update(graph.tests_by_dir.get(Path(p).parent.as_posix(), ()))
    widened, w_err = _widen_fallback_owners(graph, fb_owners, selected)
    if w_err:
        return AffectedSelection((), (), (), (), True, w_err)
    if any(not is_test_path(p) for p in changed):
        has_tool = any(p.startswith(("tooling/", "scripts/")) for p in changed)
        selected.update(
            p for p in graph.always_selected if has_tool or not p.startswith("tooling/")
        )
    ordered = tuple(sorted(p for p in selected if not p.startswith("tests/")))
    tooling = tuple(p for p in ordered if p.startswith("tooling/"))
    non_t = tuple(p for p in ordered if not p.startswith("tooling/"))
    pit_sel = tuple(p for p in non_t if p in graph.pit_tests)
    return AffectedSelection(non_t, pit_sel, tooling, widened)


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
