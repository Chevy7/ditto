"""
Unified uv-workspace runner for `tach` Python architecture enforcement.

Why this wrapper exists:
    Ditto is a 12-package ``uv`` workspace monorepo where each member declares
    its own ``pyproject.toml``. ``tach 0.35.3`` partitions ``source_roots`` by
    the nearest ancestor ``pyproject.toml`` and classifies imports crossing
    workspace members as external, which causes raw ``tach check`` to skip
    cross-package boundaries, cross-package ``[[interfaces]]``, and cross-
    package cycle checks.

    This module projects the configured ``source_roots`` and root ``tach.toml``
    into an ephemeral, concurrency-safe hardlink staging directory (omitting
    nested ``pyproject.toml`` files) so ``tach.extension`` evaluates the entire
    12-package workspace as one unified first-party graph in ~1.4s, enforcing:
    - module dependency boundaries and ``[[interfaces]]``;
    - exact dependency declarations (no idle ``depends_on``);
    - fail-closed configuration validation (``NoFirstPartyImportsFound``,
      ``ModuleNotFound``, unknown interface targets);
    - file-level and all-depth sibling-subpackage acyclic checks via ``tach``'s
      Rust ``DependentMap`` + Tarjan SCC (preserving and strengthening
      ``.importlinter``'s ``acyclic_siblings`` down to every file).
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import shutil
import sys
import tempfile
import tomllib
from collections import defaultdict
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast


class _TachDiagnostic(Protocol):
    def is_error(self) -> bool: ...
    def is_configuration(self) -> bool: ...
    def to_string(self) -> str: ...
    def pyfile_path(self) -> str | None: ...
    def pyline_number(self) -> int | None: ...


class _TachDepConfig(Protocol):
    path: str


class _TachUnusedDep(Protocol):
    path: str
    dependencies: list[_TachDepConfig]


class _TachProjectConfig(Protocol):
    exact: bool
    forbid_circular_dependencies: bool
    source_roots: list[Path]


class _TachDependentMap(Protocol):
    def rebuild(self) -> None: ...
    def write_to_file(self, path: Path) -> None: ...


class _TachDirection(Protocol):
    Dependencies: object


class _TachExtension(Protocol):
    Direction: _TachDirection
    DependentMap: Callable[[Path, _TachProjectConfig, object], _TachDependentMap]

    def parse_project_config(
        self, filepath: Path
    ) -> tuple[_TachProjectConfig, bool]: ...
    def check(
        self,
        project_root: Path,
        project_config: _TachProjectConfig,
        dependencies: bool,
        interfaces: bool,
    ) -> list[_TachDiagnostic]: ...
    def detect_unused_dependencies(
        self,
        project_root: Path,
        project_config: _TachProjectConfig,
    ) -> list[_TachUnusedDep]: ...
    def format_diagnostics(self, diagnostics: list[_TachDiagnostic]) -> str: ...
    def serialize_diagnostics_json(
        self, diagnostics: list[_TachDiagnostic], pretty_print: bool
    ) -> str: ...


def _load_tach() -> tuple[_TachExtension, type[Exception], type[Exception]]:
    ext = cast("_TachExtension", importlib.import_module("tach.extension"))
    errs = importlib.import_module("tach.errors")
    return (
        ext,
        cast("type[Exception]", errs.TachCircularDependencyError),
        cast("type[Exception]", errs.TachVisibilityError),
    )


REPO_ROOT = Path(__file__).resolve().parents[2]
_SKIP_DIRS = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tach",
        ".git",
        ".venv",
        "node_modules",
    }
)
_STAGE_EXTENSIONS = (".py", ".pyi")
_REGEX_META_CHARS = frozenset(".*+?[](){}^$|\\")


@dataclass(frozen=True)
class TachDiagnosticRecord:
    """Normalized diagnostic record emitted by `tach`."""

    file_path: str
    line_number: int
    code: str
    severity: str
    message: str


@dataclass(frozen=True)
class TachCheckResult:
    """Structured result of a unified workspace `tach` check."""

    exit_code: int
    diagnostics: tuple[TachDiagnosticRecord, ...]
    unused_dependencies: tuple[tuple[str, tuple[str, ...]], ...]
    circular_dependencies: tuple[str, ...]
    visibility_errors: tuple[str, ...]
    empty_scan: bool
    formatted_output: str


def _error_result(
    code: str,
    message: str,
    *,
    circular_dependencies: tuple[str, ...] = (),
    visibility_errors: tuple[str, ...] = (),
) -> TachCheckResult:
    return TachCheckResult(
        exit_code=1,
        diagnostics=(
            TachDiagnosticRecord(
                file_path="",
                line_number=1,
                code=code,
                severity="error",
                message=message,
            ),
        ),
        unused_dependencies=(),
        circular_dependencies=circular_dependencies,
        visibility_errors=visibility_errors,
        empty_scan=False,
        formatted_output=message,
    )


def _hardlink_or_copy(src: Path, dst: Path) -> None:
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except FileExistsError:
        return
    except OSError:
        shutil.copy2(src, dst)


def _validate_source_root(project_root: Path, rel_root: str) -> Path:
    normalized_raw = rel_root.replace("\\", "/")
    if normalized_raw != "." and (
        normalized_raw.startswith("./") or "/./" in normalized_raw
    ):
        msg = (
            "Invalid tach source_root (leading/embedded './' is silently "
            + f"skipped by tach): {rel_root!r}"
        )
        raise ValueError(msg)
    candidate = Path(rel_root)
    if candidate.is_absolute() or ".." in candidate.parts:
        msg = f"Invalid tach source_root (must be repo-relative): {rel_root!r}"
        raise ValueError(msg)
    resolved_src = (project_root / candidate).resolve()
    try:
        resolved_src.relative_to(project_root)
    except ValueError as exc:
        msg = f"Configured tach source_root escapes project root: {rel_root!r}"
        raise ValueError(msg) from exc
    if not resolved_src.is_dir():
        msg = f"Configured tach source_root does not exist: {rel_root}"
        raise FileNotFoundError(msg)
    return resolved_src


def _stage_source_root(
    project_root: Path,
    stage_root: Path,
    rel_root: str,
) -> None:
    src_root = _validate_source_root(project_root, rel_root)
    resolved_stage = stage_root.resolve()
    rel_target = Path(rel_root)
    dst_root = stage_root if rel_target == Path() else stage_root / rel_target

    for dirpath_str, dirnames, filenames in os.walk(src_root):
        dirpath = Path(dirpath_str)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _SKIP_DIRS
            and not d.endswith(".egg-info")
            and (dirpath / d).resolve() != resolved_stage
        )
        rel_dir = dirpath.relative_to(src_root)
        out_dir = dst_root if rel_dir == Path() else dst_root / rel_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            if filename.endswith(_STAGE_EXTENSIONS):
                _hardlink_or_copy(dirpath / filename, out_dir / filename)


def _resolve_stage_parent(project_root: Path) -> Path | None:
    candidate = project_root / ".tach"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return candidate


@contextmanager
def _workspace_stage(
    project_root: Path,
    config_path: Path,
) -> Generator[tuple[Path, dict[str, Any]]]:
    raw_config = config_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(raw_config)
    raw_roots = parsed.get("source_roots", ["."])
    if not isinstance(raw_roots, list) or not all(
        isinstance(r, str) for r in raw_roots
    ):
        msg = f"Invalid source_roots in {config_path}"
        raise ValueError(msg)

    # Deduplicate while preserving order; validate all roots before staging
    source_roots = list(dict.fromkeys(raw_roots))
    for rel_root in source_roots:
        _validate_source_root(project_root, rel_root)

    parent = _resolve_stage_parent(project_root)
    with tempfile.TemporaryDirectory(
        prefix="stage-",
        dir=str(parent) if parent is not None else None,
    ) as tmp_dir:
        stage = Path(tmp_dir)
        worker_count = max(1, min(8, len(source_roots)))
        if worker_count == 1:
            for rel_root in source_roots:
                _stage_source_root(project_root, stage, rel_root)
        else:
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                futures = [
                    pool.submit(_stage_source_root, project_root, stage, rel_root)
                    for rel_root in source_roots
                ]
                for future in futures:
                    future.result()
        (stage / "tach.toml").write_text(raw_config, encoding="utf-8")
        yield stage, parsed


def _extract_code(details: object) -> str:
    if isinstance(details, dict):
        for group_val in details.values():
            if isinstance(group_val, dict) and group_val:
                return str(next(iter(group_val.keys())))
    return "tach-boundary"


def _normalize_stage_path(raw_path: str, stage: Path) -> str:
    if not raw_path:
        return ""
    stage_prefix = f"{stage.as_posix().rstrip('/')}/"
    resolved_prefix = f"{stage.resolve().as_posix().rstrip('/')}/"
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith(stage_prefix):
        return normalized.removeprefix(stage_prefix)
    if normalized.startswith(resolved_prefix):
        return normalized.removeprefix(resolved_prefix)
    return normalized


def _parse_diagnostics(
    ext: _TachExtension,
    diagnostics: list[_TachDiagnostic],
    stage: Path,
) -> tuple[list[TachDiagnosticRecord], bool]:
    if not diagnostics:
        return [], False
    payload_text = ext.serialize_diagnostics_json(diagnostics, pretty_print=False)
    items: list[dict[str, Any]] = json.loads(payload_text)
    records: list[TachDiagnosticRecord] = []
    empty_scan = False
    for diag, item in zip(diagnostics, items, strict=True):
        if "Located" in item and isinstance(item["Located"], dict):
            loc = item["Located"]
            code = _extract_code(loc.get("details", {}))
            records.append(
                TachDiagnosticRecord(
                    file_path=_normalize_stage_path(
                        str(loc.get("file_path", "")), stage
                    ),
                    line_number=int(loc.get("line_number") or 1),
                    code=code,
                    severity=str(loc.get("severity", "error")).lower(),
                    message=diag.to_string(),
                )
            )
        elif "Global" in item and isinstance(item["Global"], dict):
            glob = item["Global"]
            code = _extract_code(glob.get("details", {}))
            if code == "NoFirstPartyImportsFound":
                empty_scan = True
            severity = str(glob.get("severity", "warning")).lower()
            # Fail closed on stale/missing modules or other config errors
            if diag.is_configuration() or code == "ModuleNotFound":
                severity = "error"
            records.append(
                TachDiagnosticRecord(
                    file_path="",
                    line_number=1,
                    code=code,
                    severity=severity,
                    message=diag.to_string(),
                )
            )
        else:
            records.append(
                TachDiagnosticRecord(
                    file_path=_normalize_stage_path(diag.pyfile_path() or "", stage),
                    line_number=diag.pyline_number() or 1,
                    code="tach-boundary",
                    severity="error" if diag.is_error() else "warning",
                    message=diag.to_string(),
                )
            )
    return records, empty_scan


def _declared_module_paths(parsed_cfg: dict[str, Any]) -> set[str]:
    declared: set[str] = set()
    for mod in parsed_cfg.get("modules", []):
        if not isinstance(mod, dict):
            continue
        if "path" in mod:
            declared.add(str(mod["path"]))
        if isinstance(mod.get("paths"), list):
            declared.update(str(p) for p in mod["paths"])
    return declared


def _is_valid_interface_from_entry(token: str, declared: set[str]) -> bool:
    if token in declared:
        return True
    if any(ch in _REGEX_META_CHARS for ch in token.replace(".", "")):
        try:
            pattern = re.compile(token)
        except re.error:
            return False
        return any(pattern.fullmatch(mod) is not None for mod in declared)
    return False


def _validate_interface_module_references(
    parsed_cfg: dict[str, Any],
) -> list[TachDiagnosticRecord]:
    """Fail closed if ``[[interfaces]]`` ``from``/``visibility`` target dead modules."""
    declared = _declared_module_paths(parsed_cfg)
    errors: list[TachDiagnosticRecord] = []
    for iface in parsed_cfg.get("interfaces", []):
        if not isinstance(iface, dict):
            continue
        for field_name in ("from", "visibility"):
            entries = iface.get(field_name) or []
            if not isinstance(entries, list):
                continue
            for entry in entries:
                token = str(entry)
                valid = (
                    _is_valid_interface_from_entry(token, declared)
                    if field_name == "from"
                    else token in declared
                )
                if not valid:
                    errors.append(
                        TachDiagnosticRecord(
                            file_path="tach.toml",
                            line_number=1,
                            code="UnknownInterfaceModule",
                            severity="error",
                            message=(
                                f"Interface '{field_name}' references undeclared "
                                + f"module '{token}'"
                            ),
                        )
                    )
    return errors


def _pop_scc_component(
    root_node: str,
    stack: list[str],
    on_stack: set[str],
) -> list[str]:
    comp: list[str] = []
    while True:
        member = stack.pop()
        on_stack.remove(member)
        comp.append(member)
        if member == root_node:
            return sorted(comp)


def _tarjan_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    """Return all strongly connected components of size >= 2 in deterministic order."""
    nodes = set(graph.keys()).union(*graph.values()) if graph else set()
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    for start in sorted(nodes):
        if start in indices:
            continue
        call_stack: list[tuple[str, Iterator[str]]] = [
            (start, iter(sorted(graph.get(start, ()))))
        ]
        indices[start] = lowlink[start] = index
        index += 1
        stack.append(start)
        on_stack.add(start)
        while call_stack:
            v, it = call_stack[-1]
            nxt = next(it, None)
            if nxt is None:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[v])
                if lowlink[v] == indices[v]:
                    comp = _pop_scc_component(v, stack, on_stack)
                    if len(comp) > 1:
                        sccs.append(comp)
            elif nxt not in indices:
                indices[nxt] = lowlink[nxt] = index
                index += 1
                stack.append(nxt)
                on_stack.add(nxt)
                call_stack.append((nxt, iter(sorted(graph.get(nxt, ())))))
            elif nxt in on_stack:
                lowlink[v] = min(lowlink[v], indices[nxt])
    return sorted(sccs)


def _ordered_source_roots(source_roots: list[str]) -> list[str]:
    """Sort source_roots longest-prefix-first with ``"."`` last."""
    normalized = [sr.replace("\\", "/").rstrip("/") or "." for sr in source_roots]
    return sorted(
        normalized,
        key=lambda sr: (sr == ".", -len(sr), sr),
    )


def _file_to_dotted_module(file_path: str, source_roots: list[str]) -> str:
    normalized = file_path.replace("\\", "/")
    for root_prefix in _ordered_source_roots(source_roots):
        prefix = f"{root_prefix}/" if root_prefix != "." else ""
        if not prefix or normalized.startswith(prefix):
            rel = normalized.removeprefix(prefix) if prefix else normalized
            for suffix in ("/__init__.py", "/__init__.pyi", ".py", ".pyi"):
                if rel.endswith(suffix):
                    return rel.removesuffix(suffix).replace("/", ".")
    return normalized


def _sibling_graph_for_parent(
    parent: str,
    mod_edges: dict[str, set[str]],
) -> dict[str, set[str]]:
    prefix = f"{parent}."
    sib_graph: dict[str, set[str]] = defaultdict(set)
    for src_mod, dst_mods in mod_edges.items():
        if not src_mod.startswith(prefix):
            continue
        src_child = f"{parent}.{src_mod.removeprefix(prefix).split('.', 1)[0]}"
        for dst_mod in dst_mods:
            if not dst_mod.startswith(prefix):
                continue
            dst_child = f"{parent}.{dst_mod.removeprefix(prefix).split('.', 1)[0]}"
            if src_child != dst_child:
                sib_graph[src_child].add(dst_child)
    return sib_graph


def _detect_file_and_sibling_cycles(
    raw_dep_map: dict[str, list[str]],
    source_roots: list[str],
) -> list[tuple[str, list[str]]]:
    """Find file-level and all-depth sibling-subpackage circular dependencies."""
    mod_edges: dict[str, set[str]] = defaultdict(set)
    for src_file, dst_files in raw_dep_map.items():
        src_mod = _file_to_dotted_module(src_file, source_roots)
        for dst_file in dst_files:
            dst_mod = _file_to_dotted_module(dst_file, source_roots)
            if src_mod != dst_mod:
                mod_edges[src_mod].add(dst_mod)

    cycles: list[tuple[str, list[str]]] = [
        ("file", comp) for comp in _tarjan_sccs(mod_edges)
    ]
    all_mods = set(mod_edges.keys()).union(*mod_edges.values()) if mod_edges else set()
    parents = {
        ".".join(parts[:idx])
        for mod in all_mods
        if len(parts := mod.split(".")) > 1
        for idx in range(1, len(parts))
    }
    seen_sets = {tuple(comp) for _, comp in cycles}
    for parent in sorted(parents):
        for comp in _tarjan_sccs(_sibling_graph_for_parent(parent, mod_edges)):
            key = tuple(comp)
            if key not in seen_sets:
                seen_sets.add(key)
                cycles.append(("sibling", comp))
    return cycles


def _build_dependency_map(
    ext: _TachExtension,
    stage: Path,
    project_config: _TachProjectConfig,
) -> dict[str, list[str]]:
    dep_map = ext.DependentMap(stage, project_config, ext.Direction.Dependencies)
    dep_map.rebuild()
    out_file = stage / ".tach-dep-map.json"
    dep_map.write_to_file(out_file)
    return cast(
        "dict[str, list[str]]", json.loads(out_file.read_text(encoding="utf-8"))
    )


def _format_check_output(
    ext: _TachExtension,
    stage: Path,
    diagnostics: list[_TachDiagnostic],
    records: list[TachDiagnosticRecord],
    cycle_lines: list[str],
    unused_records: list[tuple[str, tuple[str, ...]]],
    *,
    empty_scan: bool,
) -> str:
    output_parts: list[str] = []
    if diagnostics:
        formatted = ext.format_diagnostics(diagnostics=diagnostics)
        output_parts.append(
            formatted.replace(f"{stage.as_posix().rstrip('/')}/", "").replace(
                f"{stage.resolve().as_posix().rstrip('/')}/", ""
            )
        )
    output_parts.extend(
        f"tach.toml: {rec.message}"
        for rec in records
        if rec.code == "UnknownInterfaceModule"
    )
    output_parts.extend(cycle_lines)
    if unused_records:
        output_parts.append(
            "\n".join(
                [
                    "Unused Dependencies:",
                    *[
                        f"  '{mod}' does not depend on: {list(deps)}"
                        for mod, deps in unused_records
                    ],
                ]
            )
        )
    if empty_scan:
        output_parts.append(
            "FAIL-CLOSED: tach reported NoFirstPartyImportsFound; "
            + "verify source_roots in tach.toml."
        )
    return "\n".join(output_parts).strip()


def run_tach_check(
    project_root: Path = REPO_ROOT,
    *,
    config_path: Path | None = None,
    exact: bool | None = None,
    dependencies: bool = True,
    interfaces: bool = True,
) -> TachCheckResult:
    """Run unified workspace `tach` boundary, interface, cycle, and exactness checks."""
    resolved_root = project_root.resolve()
    resolved_config = (
        config_path.resolve()
        if config_path is not None
        else resolved_root / "tach.toml"
    )
    if not resolved_config.is_file():
        return _error_result(
            "MissingConfig",
            f"Configuration file not found: {resolved_config}",
        )

    ext, circular_error_cls, visibility_error_cls = _load_tach()

    with _workspace_stage(resolved_root, resolved_config) as (stage, parsed_cfg):
        project_config, _ = ext.parse_project_config(stage / "tach.toml")
        check_exact = project_config.exact if exact is None else exact
        check_cycles = dependencies and project_config.forbid_circular_dependencies
        source_roots = [sr.as_posix() for sr in project_config.source_roots]

        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                chk_fut = pool.submit(
                    ext.check, stage, project_config, dependencies, interfaces
                )
                unused_fut = (
                    pool.submit(ext.detect_unused_dependencies, stage, project_config)
                    if dependencies and check_exact
                    else None
                )
                depmap_fut = (
                    pool.submit(_build_dependency_map, ext, stage, project_config)
                    if check_cycles
                    else None
                )
                diagnostics = chk_fut.result()
                raw_unused = unused_fut.result() if unused_fut is not None else []
                raw_depmap = depmap_fut.result() if depmap_fut is not None else None
        except circular_error_cls as exc:
            cycle_paths = tuple(
                sorted(str(p) for p in getattr(exc, "dependencies", ()))
            )
            msg = "\n".join(
                f"Circular dependency detected for module '{mod}'"
                for mod in cycle_paths
            )
            return _error_result(
                "CircularDependency", msg, circular_dependencies=cycle_paths
            )
        except visibility_error_cls as exc:
            vis_errors = tuple(
                sorted(str(err) for err in getattr(exc, "visibility_errors", ()))
            )
            return _error_result(
                "VisibilityError", "\n".join(vis_errors), visibility_errors=vis_errors
            )

        records, empty_scan = _parse_diagnostics(ext, diagnostics, stage)
        if interfaces:
            records.extend(_validate_interface_module_references(parsed_cfg))

        cycle_modules: set[str] = set()
        cycle_lines: list[str] = []
        if raw_depmap is not None:
            for scope, comp in _detect_file_and_sibling_cycles(
                raw_depmap, source_roots
            ):
                cycle_modules.update(comp)
                msg = f"Circular {scope} dependency cycle detected: " + " <-> ".join(
                    comp
                )
                cycle_lines.append(msg)
                records.append(
                    TachDiagnosticRecord(
                        file_path="",
                        line_number=1,
                        code="CircularDependency",
                        severity="error",
                        message=msg,
                    )
                )

        records.sort(
            key=lambda r: (r.file_path, r.line_number, r.code, r.severity, r.message)
        )
        unused_records = sorted(
            (item.path, tuple(sorted(dep.path for dep in item.dependencies)))
            for item in raw_unused
            if item.dependencies
        )
        formatted_output = _format_check_output(
            ext,
            stage,
            diagnostics,
            records,
            cycle_lines,
            unused_records,
            empty_scan=empty_scan,
        )
        has_errors = (
            any(rec.severity == "error" for rec in records)
            or bool(unused_records)
            or bool(cycle_modules)
            or empty_scan
        )
        return TachCheckResult(
            exit_code=1 if has_errors else 0,
            diagnostics=tuple(records),
            unused_dependencies=tuple(unused_records),
            circular_dependencies=tuple(sorted(cycle_modules)),
            visibility_errors=(),
            empty_scan=empty_scan,
            formatted_output=formatted_output,
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tooling.quality.tach_check",
        description="Run unified uv-workspace tach architecture checks.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root containing tach.toml (default: repo root).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Explicit path to tach.toml.",
    )
    parser.add_argument(
        "--exact",
        action="store_true",
        default=False,
        help="Enforce exact dependencies (on when exact = true in tach.toml).",
    )
    parser.add_argument(
        "--dependencies",
        action="store_true",
        default=False,
        help="Check module dependency constraints only.",
    )
    parser.add_argument(
        "--interfaces",
        action="store_true",
        default=False,
        help="Check module interface constraints only.",
    )
    parser.add_argument(
        "--output",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for unified workspace tach architecture checks."""
    args = _build_parser().parse_args(argv)
    check_deps = (
        True if (not args.dependencies and not args.interfaces) else args.dependencies
    )
    check_ifaces = (
        True if (not args.dependencies and not args.interfaces) else args.interfaces
    )
    result = run_tach_check(
        args.root,
        config_path=args.config,
        exact=True if args.exact else None,
        dependencies=check_deps,
        interfaces=check_ifaces,
    )

    if args.output == "json":
        payload = {
            "exit_code": result.exit_code,
            "empty_scan": result.empty_scan,
            "diagnostics": [
                {
                    "file_path": d.file_path,
                    "line_number": d.line_number,
                    "code": d.code,
                    "severity": d.severity,
                    "message": d.message,
                }
                for d in result.diagnostics
            ],
            "unused_dependencies": [
                {"module": mod, "dependencies": list(deps)}
                for mod, deps in result.unused_dependencies
            ],
            "circular_dependencies": list(result.circular_dependencies),
            "visibility_errors": list(result.visibility_errors),
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return result.exit_code

    if result.formatted_output:
        print(result.formatted_output, file=sys.stderr)
    if result.exit_code == 0:
        print("All modules validated (tach unified workspace check).", file=sys.stderr)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
