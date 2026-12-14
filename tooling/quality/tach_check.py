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
    12-package workspace as one unified first-party graph in < 1s.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast


class _TachDiagnostic(Protocol):
    def is_error(self) -> bool: ...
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


class _TachExtension(Protocol):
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
    def sync_project(
        self,
        project_root: Path,
        project_config: _TachProjectConfig,
        add: bool = False,
    ) -> None: ...


def _load_tach() -> tuple[_TachExtension, type[Exception], type[Exception]]:
    ext = cast("_TachExtension", importlib.import_module("tach.extension"))
    errs = importlib.import_module("tach.errors")
    return (
        ext,
        cast("type[Exception]", errs.TachCircularDependencyError),
        cast("type[Exception]", errs.TachVisibilityError),
    )


REPO_ROOT = Path(__file__).resolve().parents[2]
_SKIP_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
_STAGE_EXTENSIONS = (".py", ".pyi")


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


def _hardlink_or_copy(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _stage_source_root(project_root: Path, stage_root: Path, rel_root: str) -> None:
    src_root = project_root / rel_root
    if not src_root.is_dir():
        msg = f"Configured tach source_root does not exist: {rel_root}"
        raise FileNotFoundError(msg)

    dst_root = stage_root / rel_root
    for dirpath_str, dirnames, filenames in os.walk(src_root):
        dirnames[:] = [
            d for d in dirnames if d not in _SKIP_DIRS and not d.endswith(".egg-info")
        ]
        dirpath = Path(dirpath_str)
        rel_dir = dirpath.relative_to(src_root)
        out_dir = dst_root if rel_dir == Path() else dst_root / rel_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            if filename.endswith(_STAGE_EXTENSIONS):
                _hardlink_or_copy(dirpath / filename, out_dir / filename)


def _resolve_stage_parent(
    project_root: Path,
    stage_dir_parent: Path | None,
) -> Path | None:
    if stage_dir_parent is not None:
        stage_dir_parent.mkdir(parents=True, exist_ok=True)
        return stage_dir_parent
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
    *,
    stage_dir_parent: Path | None = None,
) -> Iterator[Path]:
    raw_config = config_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(raw_config)
    raw_roots = parsed.get("source_roots", ["."])
    if not isinstance(raw_roots, list) or not all(
        isinstance(r, str) for r in raw_roots
    ):
        msg = f"Invalid source_roots in {config_path}"
        raise ValueError(msg)
    source_roots: list[str] = raw_roots

    parent = _resolve_stage_parent(project_root, stage_dir_parent)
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
        yield stage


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
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith(stage_prefix):
        return normalized.removeprefix(stage_prefix)
    return normalized


def _parse_diagnostics(
    ext: _TachExtension,
    diagnostics: list[_TachDiagnostic],
    stage: Path,
) -> tuple[tuple[TachDiagnosticRecord, ...], bool]:
    if not diagnostics:
        return (), False
    payload_text = ext.serialize_diagnostics_json(diagnostics, pretty_print=False)
    items: list[dict[str, Any]] = json.loads(payload_text)
    records: list[TachDiagnosticRecord] = []
    empty_scan = False
    for diag, item in zip(diagnostics, items, strict=True):
        if "Located" in item and isinstance(item["Located"], dict):
            loc = item["Located"]
            details = loc.get("details", {})
            code = _extract_code(details)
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
            details = glob.get("details", {})
            code = _extract_code(details)
            if code == "NoFirstPartyImportsFound":
                empty_scan = True
            records.append(
                TachDiagnosticRecord(
                    file_path="",
                    line_number=1,
                    code=code,
                    severity=str(glob.get("severity", "warning")).lower(),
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
    return tuple(records), empty_scan


def run_tach_check(
    project_root: Path = REPO_ROOT,
    *,
    config_path: Path | None = None,
    exact: bool | None = None,
    dependencies: bool = True,
    interfaces: bool = True,
    stage_dir_parent: Path | None = None,
) -> TachCheckResult:
    """Run `tach` boundary, interface, cycle, and exactness checks on the workspace."""
    resolved_root = project_root.resolve()
    resolved_config = (
        config_path.resolve()
        if config_path is not None
        else resolved_root / "tach.toml"
    )
    if not resolved_config.is_file():
        return TachCheckResult(
            exit_code=1,
            diagnostics=(
                TachDiagnosticRecord(
                    file_path="",
                    line_number=1,
                    code="MissingConfig",
                    severity="error",
                    message=f"Configuration file not found: {resolved_config}",
                ),
            ),
            unused_dependencies=(),
            circular_dependencies=(),
            visibility_errors=(),
            empty_scan=False,
            formatted_output=f"Configuration file not found: {resolved_config}",
        )

    ext, circular_error_cls, visibility_error_cls = _load_tach()

    with _workspace_stage(
        resolved_root,
        resolved_config,
        stage_dir_parent=stage_dir_parent,
    ) as stage:
        project_config, _ = ext.parse_project_config(stage / "tach.toml")
        check_exact = (
            project_config.exact if exact is None else (exact or project_config.exact)
        )

        try:
            diagnostics = ext.check(
                project_root=stage,
                project_config=project_config,
                dependencies=dependencies,
                interfaces=interfaces,
            )
        except circular_error_cls as exc:
            raw_deps = getattr(exc, "dependencies", ())
            cycle_paths = tuple(str(p) for p in raw_deps)
            msg = "\n".join(
                f"Circular dependency detected for module '{mod}'"
                for mod in cycle_paths
            )
            return TachCheckResult(
                exit_code=1,
                diagnostics=(
                    TachDiagnosticRecord(
                        file_path="",
                        line_number=1,
                        code="CircularDependency",
                        severity="error",
                        message=msg,
                    ),
                ),
                unused_dependencies=(),
                circular_dependencies=cycle_paths,
                visibility_errors=(),
                empty_scan=False,
                formatted_output=msg,
            )
        except visibility_error_cls as exc:
            raw_vis = getattr(exc, "visibility_errors", ())
            vis_errors = tuple(str(err) for err in raw_vis)
            msg = "\n".join(vis_errors)
            return TachCheckResult(
                exit_code=1,
                diagnostics=(
                    TachDiagnosticRecord(
                        file_path="",
                        line_number=1,
                        code="VisibilityError",
                        severity="error",
                        message=msg,
                    ),
                ),
                unused_dependencies=(),
                circular_dependencies=(),
                visibility_errors=vis_errors,
                empty_scan=False,
                formatted_output=msg,
            )

        records, empty_scan = _parse_diagnostics(ext, diagnostics, stage)
        output_parts: list[str] = []
        if diagnostics:
            formatted = ext.format_diagnostics(diagnostics=diagnostics)
            output_parts.append(
                formatted.replace(f"{stage.as_posix().rstrip('/')}/", "")
            )

        unused_records: list[tuple[str, tuple[str, ...]]] = []
        if dependencies and check_exact:
            unused = ext.detect_unused_dependencies(
                project_root=stage,
                project_config=project_config,
            )
            for item in unused:
                dep_paths = tuple(dep.path for dep in item.dependencies)
                unused_records.append((item.path, dep_paths))
            if unused_records:
                unused_lines = [
                    "Unused Dependencies:",
                    *[
                        f"  '{mod}' does not depend on: {list(deps)}"
                        for mod, deps in unused_records
                    ],
                ]
                output_parts.append("\n".join(unused_lines))

        if empty_scan:
            output_parts.append(
                "FAIL-CLOSED: tach reported NoFirstPartyImportsFound; "
                + "verify source_roots in tach.toml."
            )

        has_errors = (
            any(rec.severity == "error" for rec in records)
            or bool(unused_records)
            or empty_scan
        )
        return TachCheckResult(
            exit_code=1 if has_errors else 0,
            diagnostics=records,
            unused_dependencies=tuple(unused_records),
            circular_dependencies=(),
            visibility_errors=(),
            empty_scan=empty_scan,
            formatted_output="\n".join(output_parts).strip(),
        )


def sync_tach_config(
    project_root: Path = REPO_ROOT,
    *,
    config_path: Path | None = None,
    add: bool = False,
) -> None:
    """Sync `tach.toml` dependencies across the unified 12-package workspace."""
    resolved_root = project_root.resolve()
    resolved_config = (
        config_path.resolve()
        if config_path is not None
        else resolved_root / "tach.toml"
    )
    ext, _, _ = _load_tach()
    with _workspace_stage(resolved_root, resolved_config) as stage:
        project_config, _ = ext.parse_project_config(stage / "tach.toml")
        ext.sync_project(stage, project_config, add=add)
        synced = (stage / "tach.toml").read_text(encoding="utf-8")
        resolved_config.write_text(synced, encoding="utf-8")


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
    parser.add_argument(
        "--sync",
        action="store_true",
        default=False,
        help="Sync tach.toml dependencies against the unified workspace graph.",
    )
    parser.add_argument(
        "--add",
        action="store_true",
        default=False,
        help="With --sync: add missing dependencies without pruning unused ones.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for unified workspace tach checks and config sync."""
    args = _build_parser().parse_args(argv)
    if args.sync:
        sync_tach_config(args.root, config_path=args.config, add=args.add)
        print("Synced tach.toml against unified workspace graph.", file=sys.stderr)
        return 0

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
