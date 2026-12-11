"""
Local fail-closed coverage gate for backend and web suites.

Pure Python stdlib (no third-party packages) so both Python CI jobs and
Python-venv-free Web CI jobs can enforce identical coverage floors locally:

1. Backend total line coverage >= line floor (default 90%).
2. Backend branch coverage >= ratchet baseline (when baseline is provided).
3. Backend critical packages (backtest/execution/portfolio/risk) >= 90%.
4. Dual-stack PR patch coverage >= 90% over executable changed lines.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

CRITICAL_PREFIXES = (
    "packages/backtest/src/",
    "packages/execution/src/",
    "packages/portfolio/src/",
    "packages/risk/src/",
)
_MIN_PACKAGE_SRC_PARTS = 4
_WEB_PREFIX = "apps/web/src/"
_WEB_EXTENSIONS = (".ts", ".tsx")
_WEB_TEST_SUFFIXES = (".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")
_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_MAX_UNCOVERED_LINES_PER_CHECK = 50
_PCT_SCALE = 100.0


class CoverageGateError(RuntimeError):
    """Raised when coverage input or git diff cannot be validated fail-closed."""


@dataclass(frozen=True)
class GateFloors:
    """Numeric floor ratios in (0, 1] enforced by the coverage gate."""

    line: float = 0.90
    critical: float = 0.90
    patch: float = 0.90


@dataclass(frozen=True)
class GateCheck:
    """Outcome of a single coverage red-line check."""

    name: str
    passed: bool
    summary: str
    uncovered: tuple[str, ...] = ()


@dataclass(frozen=True)
class GateReport:
    """Aggregated result of all evaluated coverage red lines."""

    checks: tuple[GateCheck, ...]

    @property
    def passed(self) -> bool:
        """Return True iff every evaluated check passed."""
        return all(check.passed for check in self.checks)


def _strip_leading_dot_slash(path: str) -> str:
    """Strip leading ``./`` prefixes without mangling dotfiles like ``.github/...``."""
    result = path.replace("\\", "/")
    while result.startswith("./"):
        result = result[2:]
    return result


def is_ignored_path(path: str) -> bool:
    """Return True when a repo-relative path matches Codecov/Vitest exclusions."""
    normalized = _strip_leading_dot_slash(path)
    if "/tests/" in normalized or normalized.startswith("tests/"):
        return True
    if normalized == "conftest.py" or normalized.endswith("/conftest.py"):
        return True
    if normalized.startswith(
        ("apps/web/src/api/generated/", "apps/web/src/test/")
    ) or normalized in {"apps/web/src/routeTree.gen.ts", "apps/web/src/main.tsx"}:
        return True
    return normalized.endswith((".type-test.ts", ".d.ts", *_WEB_TEST_SUFFIXES))


def normalize_repo_path(raw: str, root: Path) -> str:
    """Normalize a coverage file key (relative or absolute) to repo-relative POSIX."""
    cleaned = raw.replace("\\", "/")
    candidate = Path(cleaned)
    if candidate.is_absolute():
        resolved_root = root.resolve()
        try:
            return candidate.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            pass
        for anchor in ("apps/web/src/", "apps/backend/src/", "packages/"):
            marker = f"/{anchor}"
            if marker in cleaned:
                return cleaned[cleaned.index(marker) + 1 :]
    return _strip_leading_dot_slash(cleaned)


def _is_backend_source_path(path: str) -> bool:
    """Return True when ``path`` is a measured backend production Python source."""
    if not path.endswith(".py") or is_ignored_path(path):
        return False
    if path.startswith("apps/backend/src/"):
        return True
    parts = path.split("/")
    return (
        len(parts) >= _MIN_PACKAGE_SRC_PARTS
        and parts[0] == "packages"
        and parts[2] == "src"
    )


def _is_web_source_path(path: str) -> bool:
    """Return True when ``path`` is a measured Web production source."""
    return (
        not is_ignored_path(path)
        and path.startswith(_WEB_PREFIX)
        and path.endswith(_WEB_EXTENSIONS)
    )


def _advance_hunk_counters(line: str, old_rem: int, new_rem: int) -> tuple[int, int]:
    if line.startswith(" "):
        return max(0, old_rem - 1), max(0, new_rem - 1)
    if line.startswith("-"):
        return max(0, old_rem - 1), new_rem
    if line.startswith("+"):
        return old_rem, max(0, new_rem - 1)
    return old_rem, new_rem


def _parse_plus_header(line: str) -> str | None:
    target = line[4:].strip()
    if target == "/dev/null":
        return None
    return target.removeprefix("b/").replace("\\", "/")


def parse_unified_diff(diff_text: str) -> dict[str, set[int]]:
    """Extract added or modified 1-based line numbers per file from unified=0 diff."""
    changed: dict[str, set[int]] = {}
    current_path: str | None = None
    awaiting_plus = False
    old_rem = 0
    new_rem = 0
    for line in diff_text.splitlines():
        if old_rem > 0 or new_rem > 0:
            old_rem, new_rem = _advance_hunk_counters(line, old_rem, new_rem)
            continue
        if line.startswith("diff --git "):
            current_path, awaiting_plus = None, False
            continue
        if line.startswith("--- "):
            awaiting_plus = True
            continue
        if awaiting_plus and line.startswith("+++ "):
            current_path, awaiting_plus = _parse_plus_header(line), False
            continue
        awaiting_plus = False
        if current_path is None or not line.startswith("@@ "):
            continue
        match = _HUNK_HEADER.match(line)
        if match is None:
            continue
        old_rem = int(match.group(2)) if match.group(2) is not None else 1
        start = int(match.group(3))
        new_rem = int(match.group(4)) if match.group(4) is not None else 1
        if new_rem > 0:
            changed.setdefault(current_path, set()).update(
                range(start, start + new_rem)
            )
    return changed


def collect_diff_lines(base: str, root: Path) -> dict[str, set[int]]:
    """Collect added/modified line numbers between ``base`` and ``HEAD``."""
    base_ref = base.strip()
    if not base_ref or base_ref.startswith("-"):
        raise CoverageGateError(
            "invalid --base git ref: must be non-empty and must not start with '-'"
        )
    git_bin = shutil.which("git")
    if git_bin is None:
        raise CoverageGateError("git executable not found on PATH")
    command = [
        git_bin,
        "-c",
        "core.quotepath=false",
        "diff",
        "--unified=0",
        "--no-renames",
        f"{base_ref}...HEAD",
    ]
    try:
        result = subprocess.run(  # noqa: S603 - fixed git diff command with explicit args
            command,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except OSError as error:
        raise CoverageGateError(f"failed to invoke git diff: {error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        raise CoverageGateError(f"git diff {base_ref}...HEAD failed: {detail}")
    return parse_unified_diff(result.stdout)


def _load_json_object(path: Path, label: str) -> dict[str, object]:
    if not path.is_file():
        raise CoverageGateError(f"{label} file not found: {path}")
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CoverageGateError(f"{label} is not valid JSON ({path}): {error}") from (
            error
        )
    if not isinstance(loaded, dict):
        raise CoverageGateError(f"{label} root must be a JSON object: {path}")
    return loaded


def _require_non_negative_int(
    mapping: Mapping[str, object], key: str, context: str
) -> int:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CoverageGateError(f"{context}.{key} must be a non-negative integer")
    return value


def _require_int_list(
    mapping: Mapping[str, object], key: str, context: str
) -> list[int]:
    value = mapping.get(key)
    if not isinstance(value, list) or not all(
        isinstance(item, int) and not isinstance(item, bool) for item in value
    ):
        raise CoverageGateError(f"{context}.{key} must be a list of integers")
    return list(value)


def _require_floor(value: float, name: str) -> float:
    if not (0.0 < value <= 1.0):
        raise CoverageGateError(f"{name} must be in (0, 1], got {value}")
    return value


def _load_branch_baseline(path: Path) -> float:
    data = _load_json_object(path, "branch baseline")
    raw = data.get("backend_branch_pct")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise CoverageGateError("branch baseline backend_branch_pct must be a number")
    baseline = float(raw)
    if not (0.0 < baseline <= _PCT_SCALE):
        raise CoverageGateError(
            f"branch baseline backend_branch_pct must be in (0, 100], got {baseline}"
        )
    return baseline


def _normalized_backend_files(
    backend_data: Mapping[str, object], root: Path
) -> dict[str, dict[str, object]]:
    files = backend_data.get("files")
    if not isinstance(files, dict):
        raise CoverageGateError("backend coverage JSON is missing 'files' object")
    normalized: dict[str, dict[str, object]] = {}
    for raw_path, entry in files.items():
        if not isinstance(raw_path, str) or not isinstance(entry, dict):
            raise CoverageGateError("backend coverage 'files' contains invalid entry")
        normalized[normalize_repo_path(raw_path, root)] = entry
    return normalized


def _check_backend_line_floor(
    totals: Mapping[str, object], line_floor: float
) -> GateCheck:
    covered = _require_non_negative_int(totals, "covered_lines", "totals")
    statements = _require_non_negative_int(totals, "num_statements", "totals")
    if statements == 0:
        raise CoverageGateError("backend totals.num_statements is 0; refusing to pass")
    ratio = covered / statements
    passed = ratio >= line_floor
    return GateCheck(
        name="backend-line",
        passed=passed,
        summary=(
            f"backend-line: {ratio:.2%} ({covered}/{statements}) "
            + f"{'>=' if passed else '<'} {line_floor:.2%}"
        ),
    )


def _check_backend_branch_ratchet(
    totals: Mapping[str, object], baseline_pct: float
) -> GateCheck:
    covered = _require_non_negative_int(totals, "covered_branches", "totals")
    branches = _require_non_negative_int(totals, "num_branches", "totals")
    if branches == 0:
        raise CoverageGateError("backend totals.num_branches is 0; refusing to pass")
    actual_pct = (covered / branches) * _PCT_SCALE
    passed = actual_pct >= baseline_pct
    return GateCheck(
        name="backend-branch",
        passed=passed,
        summary=(
            f"backend-branch: {actual_pct:.2f}% ({covered}/{branches}) "
            + f"{'>=' if passed else '<'} baseline {baseline_pct:.1f}%"
        ),
    )


def _check_backend_critical_floor(
    files: Mapping[str, Mapping[str, object]], critical_floor: float
) -> GateCheck:
    covered = 0
    statements = 0
    uncovered: list[str] = []
    for path in sorted(files):
        if is_ignored_path(path) or not path.startswith(CRITICAL_PREFIXES):
            continue
        entry = files[path]
        summary = entry.get("summary")
        if not isinstance(summary, dict):
            raise CoverageGateError(f"backend file {path} missing 'summary' object")
        covered += _require_non_negative_int(summary, "covered_lines", path)
        statements += _require_non_negative_int(summary, "num_statements", path)
        missing = _require_int_list(entry, "missing_lines", path)
        uncovered.extend(f"{path}:{line}" for line in missing)
    if statements == 0:
        raise CoverageGateError(
            "backend-critical matched 0 statements; refusing to pass"
        )
    ratio = covered / statements
    passed = ratio >= critical_floor
    return GateCheck(
        name="backend-critical",
        passed=passed,
        summary=(
            f"backend-critical: {ratio:.2%} ({covered}/{statements}) "
            + f"{'>=' if passed else '<'} {critical_floor:.2%}"
        ),
        uncovered=() if passed else tuple(uncovered[:_MAX_UNCOVERED_LINES_PER_CHECK]),
    )


def _check_patch_floor(
    *,
    name: str,
    file_line_states: Mapping[str, tuple[set[int], set[int]]],
    diff_lines: Mapping[str, set[int]],
    is_target: Callable[[str], bool],
    patch_floor: float,
) -> GateCheck:
    """Evaluate PR patch line coverage fail-closed across changed source files."""
    executable_total = 0
    covered_total = 0
    uncovered: list[str] = []
    unmeasured: list[str] = []
    for path in sorted(diff_lines):
        if not is_target(path):
            continue
        line_state = file_line_states.get(path)
        if line_state is None:
            unmeasured.append(path)
            continue
        executable, executed = line_state
        changed_exec = diff_lines[path] & executable
        if not changed_exec:
            continue
        changed_cov = changed_exec & executed
        executable_total += len(changed_exec)
        covered_total += len(changed_cov)
        uncovered.extend(
            f"{path}:{line}" for line in sorted(changed_exec - changed_cov)
        )
    if unmeasured:
        missing_details = tuple(
            f"{path} (missing from coverage report)"
            for path in unmeasured[:_MAX_UNCOVERED_LINES_PER_CHECK]
        )
        return GateCheck(
            name=name,
            passed=False,
            summary=(
                f"{name}: FAIL ({len(unmeasured)} changed source file(s) "
                + "missing from coverage report)"
            ),
            uncovered=missing_details,
        )
    if executable_total == 0:
        return GateCheck(
            name=name,
            passed=True,
            summary=f"{name}: n/a (0 executable lines)",
        )
    ratio = covered_total / executable_total
    passed = ratio >= patch_floor
    return GateCheck(
        name=name,
        passed=passed,
        summary=(
            f"{name}: {ratio:.2%} ({covered_total}/{executable_total}) "
            + f"{'>=' if passed else '<'} {patch_floor:.2%}"
        ),
        uncovered=() if passed else tuple(uncovered[:_MAX_UNCOVERED_LINES_PER_CHECK]),
    )


def _check_backend_patch_floor(
    files: Mapping[str, Mapping[str, object]],
    diff_lines: Mapping[str, set[int]],
    patch_floor: float,
) -> GateCheck:
    states: dict[str, tuple[set[int], set[int]]] = {}
    for path in diff_lines:
        entry = files.get(path)
        if entry is None:
            continue
        executed = set(_require_int_list(entry, "executed_lines", path))
        missing = set(_require_int_list(entry, "missing_lines", path))
        states[path] = (executed | missing, executed)
    return _check_patch_floor(
        name="backend-patch",
        file_line_states=states,
        diff_lines=diff_lines,
        is_target=_is_backend_source_path,
        patch_floor=patch_floor,
    )


def _istanbul_line_hits(entry: Mapping[str, object], path: str) -> dict[int, int]:
    """Compute Istanbul line hit counts from ``statementMap`` and ``s``."""
    statement_map = entry.get("statementMap")
    counts = entry.get("s")
    if not isinstance(statement_map, dict) or not isinstance(counts, dict):
        raise CoverageGateError(
            f"web coverage entry for {path} missing 'statementMap' or 's'"
        )
    line_hits: dict[int, int] = {}
    for stmt_id, location in statement_map.items():
        if not isinstance(location, dict):
            raise CoverageGateError(f"invalid statementMap location in {path}")
        start = location.get("start")
        if not isinstance(start, dict):
            raise CoverageGateError(f"invalid statementMap start in {path}")
        line_no = start.get("line")
        if isinstance(line_no, bool) or not isinstance(line_no, int):
            raise CoverageGateError(f"invalid statement start line in {path}")
        raw_hit = counts.get(stmt_id, 0)
        if isinstance(raw_hit, bool) or not isinstance(raw_hit, int) or raw_hit < 0:
            raise CoverageGateError(f"invalid statement hit count in {path}")
        previous = line_hits.get(line_no)
        if previous is None or raw_hit > previous:
            line_hits[line_no] = raw_hit
    return line_hits


def _normalized_web_files(
    web_data: Mapping[str, object], root: Path
) -> dict[str, dict[int, int]]:
    if not web_data:
        raise CoverageGateError("web coverage JSON contains no file entries")
    normalized: dict[str, dict[int, int]] = {}
    for raw_path, entry in web_data.items():
        if not isinstance(raw_path, str) or not isinstance(entry, dict):
            raise CoverageGateError("web coverage JSON contains invalid file entry")
        rel_path = normalize_repo_path(raw_path, root)
        normalized[rel_path] = _istanbul_line_hits(entry, rel_path)
    return normalized


def _check_web_patch_floor(
    web_files: Mapping[str, Mapping[int, int]],
    diff_lines: Mapping[str, set[int]],
    patch_floor: float,
) -> GateCheck:
    states = {
        path: (set(hits), {line for line, count in hits.items() if count > 0})
        for path, hits in web_files.items()
    }
    return _check_patch_floor(
        name="web-patch",
        file_line_states=states,
        diff_lines=diff_lines,
        is_target=_is_web_source_path,
        patch_floor=patch_floor,
    )


def evaluate_gate(
    *,
    root: Path,
    backend_json: Path | None = None,
    web_json: Path | None = None,
    branch_baseline: Path | None = None,
    base: str | None = None,
    floors: GateFloors = GateFloors(),
    diff_lines: Mapping[str, set[int]] | None = None,
) -> GateReport:
    """Evaluate all requested coverage red lines fail-closed."""
    if backend_json is None and web_json is None:
        raise CoverageGateError("provide at least one of --backend-json or --web-json")
    _require_floor(floors.line, "--line-floor")
    _require_floor(floors.critical, "--critical-floor")
    _require_floor(floors.patch, "--patch-floor")

    resolved_diff: Mapping[str, set[int]] | None = diff_lines
    if resolved_diff is None and base is not None:
        resolved_diff = collect_diff_lines(base, root)

    checks: list[GateCheck] = []
    if backend_json is not None:
        backend_data = _load_json_object(backend_json, "backend coverage")
        totals = backend_data.get("totals")
        if not isinstance(totals, dict):
            raise CoverageGateError("backend coverage JSON is missing 'totals' object")
        backend_files = _normalized_backend_files(backend_data, root)
        checks.append(_check_backend_line_floor(totals, floors.line))
        if branch_baseline is not None:
            baseline_pct = _load_branch_baseline(branch_baseline)
            checks.append(_check_backend_branch_ratchet(totals, baseline_pct))
        checks.append(_check_backend_critical_floor(backend_files, floors.critical))
        if resolved_diff is not None:
            checks.append(
                _check_backend_patch_floor(backend_files, resolved_diff, floors.patch)
            )

    if web_json is not None:
        web_data = _load_json_object(web_json, "web coverage")
        web_files = _normalized_web_files(web_data, root)
        if resolved_diff is not None:
            checks.append(
                _check_web_patch_floor(web_files, resolved_diff, floors.patch)
            )
        else:
            checks.append(
                GateCheck(
                    name="web-patch",
                    passed=True,
                    summary="web-patch: skipped (no --base provided)",
                )
            )

    return GateReport(checks=tuple(checks))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend-json", type=Path, help="Path to coverage.json")
    parser.add_argument(
        "--web-json", type=Path, help="Path to Istanbul coverage-final.json"
    )
    parser.add_argument(
        "--branch-baseline",
        type=Path,
        help="Path to coverage_baseline.json with backend_branch_pct",
    )
    parser.add_argument("--base", help="Git ref base for PR patch coverage diff")
    parser.add_argument("--line-floor", type=float, default=0.90)
    parser.add_argument("--critical-floor", type=float, default=0.90)
    parser.add_argument("--patch-floor", type=float, default=0.90)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    return parser


def _print_report(report: GateReport) -> None:
    for check in report.checks:
        status = "PASS" if check.passed else "FAIL"
        print(f"[coverage-gate] {status} {check.summary}")
        if check.uncovered:
            print(f"[coverage-gate]   uncovered ({check.name}):")
            for location in check.uncovered:
                print(f"    {location}")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint; exits 0 when all red lines pass, 1 on any failure."""
    args = _parser().parse_args(argv)
    try:
        report = evaluate_gate(
            root=args.root.resolve(),
            backend_json=args.backend_json,
            web_json=args.web_json,
            branch_baseline=args.branch_baseline,
            base=args.base,
            floors=GateFloors(
                line=args.line_floor,
                critical=args.critical_floor,
                patch=args.patch_floor,
            ),
        )
    except CoverageGateError as error:
        print(f"[coverage-gate] ERROR: {error}", file=sys.stderr)
        return 1
    _print_report(report)
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
