"""Local fail-closed coverage gate for backend and web suites (pure stdlib)."""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

CRITICAL_PREFIXES = (
    "packages/backtest/src/",
    "packages/execution/src/",
    "packages/portfolio/src/",
    "packages/risk/src/",
)
_WEB_EXTS = (".ts", ".tsx")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_IGN_PREF = ("tests/", "apps/web/src/api/generated/", "apps/web/src/test/")
_IGN_EXACT = {"conftest.py", "apps/web/src/routeTree.gen.ts", "apps/web/src/main.tsx"}
_IGN_SFX_S = "/conftest.py,.type-test.ts,.d.ts,.test.ts,.test.tsx,.spec.ts,.spec.tsx"
_IGN_SFX = tuple(_IGN_SFX_S.split(","))
_DIFF_S = "-c core.quotepath=false diff --unified=0 --no-renames"
_DIFF_FLAGS = _DIFF_S.split()
_MAX_UNCOV, _MIN_PKG_PARTS, _PCT_MAX, _BRANCH_PAIR_LEN = 50, 4, 100.0, 2


class CoverageGateError(RuntimeError):
    """Raised when coverage input or git diff cannot be validated fail-closed."""


class GateFloors(NamedTuple):
    """Numeric floor ratios in (0, 1] enforced by the coverage gate."""

    line: float = 0.90
    critical: float = 0.90
    patch: float = 0.90


class GateCheck(NamedTuple):
    """Outcome of a single coverage red-line check."""

    name: str
    passed: bool
    summary: str
    uncovered: tuple[str, ...] = ()
    hints: tuple[str, ...] = ()


class GateReport(NamedTuple):
    """Aggregated result of all evaluated coverage red lines."""

    checks: tuple[GateCheck, ...]

    @property
    def passed(self) -> bool:
        """Return True iff every evaluated check passed."""
        return all(c.passed for c in self.checks)


class PatchCoveragePreview(NamedTuple):
    """Advisory local PR patch coverage summary from a partial/affected run."""

    name: str
    executable_lines: int
    covered_lines: int
    floor: float
    lines_needed_for_floor: int
    uncovered_lines: tuple[str, ...] = ()
    uncovered_branches: tuple[str, ...] = ()
    unmeasured_files: tuple[str, ...] = ()

    @property
    def ratio(self) -> float | None:
        """Return covered / executable ratio, or None when 0 executable lines."""
        return (
            (self.covered_lines / self.executable_lines)
            if self.executable_lines > 0
            else None
        )

    @property
    def below_floor(self) -> bool:
        """Return True when ratio is below floor or changed files went unmeasured."""
        return bool(self.unmeasured_files) or (
            self.executable_lines > 0
            and (self.covered_lines / self.executable_lines) < self.floor
        )


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise CoverageGateError(msg)


def is_ignored_path(path: str) -> bool:
    """Return True when a repo-relative path matches Codecov/Vitest exclusions."""
    norm = re.sub(r"^(?:\./+)+", "", path.replace("\\", "/"))
    return (
        "/tests/" in norm
        or norm.startswith(_IGN_PREF)
        or norm in _IGN_EXACT
        or norm.endswith(_IGN_SFX)
    )


def normalize_repo_path(raw: str, root: Path) -> str:
    """Normalize a coverage file key to repo-relative POSIX."""
    cleaned = raw.replace("\\", "/")
    if Path(cleaned).is_absolute():
        try:
            return Path(cleaned).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            for anc in ("apps/web/src/", "apps/backend/src/", "packages/"):
                if f"/{anc}" in cleaned:
                    return cleaned[cleaned.index(f"/{anc}") + 1 :]
    return re.sub(r"^(?:\./+)+", "", cleaned)


def parse_unified_diff(diff_text: str) -> dict[str, set[int]]:
    """Extract added/modified 1-based line numbers per file from unified=0 diff."""
    changed: dict[str, set[int]] = {}
    cur: str | None = None
    awaiting, old_r, new_r = False, 0, 0
    for line in diff_text.splitlines():
        if old_r or new_r:
            old_r -= line.startswith((" ", "-")) and old_r > 0
            new_r -= line.startswith((" ", "+")) and new_r > 0
            continue
        if line.startswith("diff --git "):
            cur, awaiting = None, False
        elif line.startswith("--- "):
            awaiting = True
        elif awaiting and line.startswith("+++ "):
            tgt = line[4:].strip()
            cur = (
                None
                if tgt == "/dev/null"
                else tgt.removeprefix("b/").replace("\\", "/")
            )
            awaiting = False
        else:
            awaiting = False
            if cur and line.startswith("@@ ") and (m := _HUNK_RE.match(line)):
                old_r = int(m.group(2)) if m.group(2) is not None else 1
                start = int(m.group(3))
                new_r = int(m.group(4)) if m.group(4) is not None else 1
                if new_r > 0:
                    changed.setdefault(cur, set()).update(range(start, start + new_r))
    return changed


def collect_diff_lines(base: str, root: Path) -> dict[str, set[int]]:
    """Collect added/modified line numbers between ``base`` and ``HEAD``."""
    ref = base.strip()
    _need(bool(ref) and not ref.startswith("-"), "invalid --base git ref")
    if (git := shutil.which("git")) is None:
        raise CoverageGateError("git executable not found on PATH")
    cmd = [git, *_DIFF_FLAGS, f"{ref}...HEAD"]
    try:
        res = subprocess.run(  # noqa: S603 - fixed git diff flags
            cmd, cwd=root, capture_output=True, text=True, encoding="utf-8", check=False
        )
    except OSError as err:
        raise CoverageGateError(f"failed to invoke git diff: {err}") from err
    _need(
        res.returncode == 0, f"git diff failed: {res.stderr.strip() or res.returncode}"
    )
    return parse_unified_diff(res.stdout)


def _merge_base_or_ref(git: str, base: str | None, root: Path) -> str:
    if base is None:
        return "HEAD"
    ref = base.strip()
    _need(bool(ref) and not ref.startswith("-"), "invalid --base git ref")
    mb = subprocess.run(  # noqa: S603 - fixed git merge-base call
        [git, "merge-base", ref, "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else ref


def collect_working_tree_diff_lines(
    base: str | None, root: Path
) -> dict[str, set[int]]:
    """Collect added/modified line numbers across branch commits + working tree."""
    if (git := shutil.which("git")) is None:
        raise CoverageGateError("git executable not found on PATH")
    ref = _merge_base_or_ref(git, base, root)
    try:
        res = subprocess.run(  # noqa: S603 - fixed git diff flags
            [git, *_DIFF_FLAGS, ref],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except OSError as err:
        raise CoverageGateError(f"failed to invoke git diff: {err}") from err
    _need(
        res.returncode == 0, f"git diff failed: {res.stderr.strip() or res.returncode}"
    )
    changed = parse_unified_diff(res.stdout)

    untracked = subprocess.run(  # noqa: S603 - fixed git ls-files call
        [git, "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if untracked.returncode == 0:
        for raw in untracked.stdout.split(b"\0"):
            if not raw:
                continue
            rel = raw.decode("utf-8", errors="replace").replace("\\", "/")
            if not (_is_backend_src(rel) or _is_web_src(rel)):
                continue
            disk = root / rel
            if disk.is_file():
                line_count = len(disk.read_text("utf-8", errors="ignore").splitlines())
                if line_count > 0:
                    changed.setdefault(rel, set()).update(range(1, line_count + 1))
    return changed


def _req_dict(val: object, msg: str) -> dict[str, object]:
    if not isinstance(val, dict):
        raise CoverageGateError(msg)
    return val


def _load_json(path: Path, label: str) -> dict[str, object]:
    _need(path.is_file(), f"{label} file not found: {path}")
    try:
        data: object = json.loads(path.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
        raise CoverageGateError(f"{label} invalid JSON ({path}): {err}") from err
    return _req_dict(data, f"{label} root must be a JSON object: {path}")


def _req_int(m: Mapping[str, object], key: str, ctx: str) -> int:
    v = m.get(key)
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise CoverageGateError(f"{ctx}.{key} must be a non-negative integer")
    return v


def _req_ints(m: Mapping[str, object], key: str, ctx: str) -> list[int]:
    v = m.get(key)
    if not isinstance(v, list) or not all(
        isinstance(i, int) and not isinstance(i, bool) for i in v
    ):
        raise CoverageGateError(f"{ctx}.{key} must be a list of integers")
    return list(v)


def _ratio(
    name: str,
    cov: int,
    tot: int,
    floor: float,
    uncov: Sequence[str] = (),
    hints: Sequence[str] = (),
) -> GateCheck:
    _need(tot > 0, f"{name} matched 0 statements; refusing to pass")
    ratio = cov / tot
    ok = ratio >= floor
    op = ">=" if ok else "<"
    msg = f"{name}: {ratio:.2%} ({cov}/{tot}) {op} {floor:.2%}"
    return GateCheck(
        name,
        ok,
        msg,
        () if ok else tuple(uncov[:_MAX_UNCOV]),
        tuple(hints[:_MAX_UNCOV]),
    )


def _patch(
    name: str,
    states: Mapping[str, tuple[set[int], set[int]]],
    diff: Mapping[str, set[int]],
    is_target: Callable[[str], bool],
    floor: float,
    branch_hints: Mapping[str, Sequence[str]] | None = None,
) -> GateCheck:
    ex_tot, cov_tot, uncov, unm, hints = 0, 0, [], [], []
    for path in sorted(diff):
        if not is_target(path):
            continue
        if (state := states.get(path)) is None:
            unm.append(path)
            continue
        if not (cex := diff[path] & state[0]):
            continue
        ccov = cex & state[1]
        ex_tot += len(cex)
        cov_tot += len(ccov)
        missing_here = [f"{path}:{ln}" for ln in sorted(cex - ccov)]
        uncov.extend(missing_here)
        hints.extend(missing_here)
        if branch_hints and (bh := branch_hints.get(path)):
            hints.extend(bh)
    if unm:
        miss = tuple(f"{p} (missing from coverage report)" for p in unm[:_MAX_UNCOV])
        return GateCheck(name, False, f"{name}: FAIL ({len(unm)} missing)", miss)
    if ex_tot == 0:
        return GateCheck(name, True, f"{name}: n/a (0 executable lines)")
    return _ratio(name, cov_tot, ex_tot, floor, uncov, hints)


def _is_backend_src(p: str) -> bool:
    ps = p.split("/")
    in_pkg = len(ps) >= _MIN_PKG_PARTS and ps[0] == "packages" and ps[2] == "src"
    return (
        p.endswith(".py")
        and not is_ignored_path(p)
        and (p.startswith("apps/backend/src/") or in_pkg)
    )


def _is_web_src(p: str) -> bool:
    return (
        not is_ignored_path(p)
        and p.startswith("apps/web/src/")
        and p.endswith(_WEB_EXTS)
    )


def _collect_backend_branch_hints(
    bfiles: Mapping[str, dict[str, object]],
    diff: Mapping[str, set[int]],
) -> dict[str, list[str]]:
    branch_hints: dict[str, list[str]] = {}
    for p, lines in diff.items():
        if p not in bfiles:
            continue
        raw_mb = bfiles[p].get("missing_branches")
        if not isinstance(raw_mb, list):
            continue
        for pair in raw_mb:
            if (
                isinstance(pair, list)
                and len(pair) == _BRANCH_PAIR_LEN
                and isinstance(pair[0], int)
                and pair[0] in lines
            ):
                branch_hints.setdefault(p, []).append(
                    f"{p}:{pair[0]} (uncovered branch -> {pair[1]})"
                )
    return branch_hints


def _eval_backend(
    backend_json: Path,
    root: Path,
    baseline: Path | None,
    diff: Mapping[str, set[int]] | None,
    floors: GateFloors,
) -> list[GateCheck]:
    bdata = _load_json(backend_json, "backend coverage")
    totals = _req_dict(bdata.get("totals"), "backend coverage missing 'totals'")
    raw_files = _req_dict(bdata.get("files"), "backend coverage missing 'files'")
    bfiles = {
        normalize_repo_path(k, root): _req_dict(v, "invalid backend entry")
        for k, v in raw_files.items()
    }
    cov, stm = (
        _req_int(totals, "covered_lines", "totals"),
        _req_int(totals, "num_statements", "totals"),
    )
    checks = [_ratio("backend-line", cov, stm, floors.line)]
    if baseline is not None:
        raw_b = _load_json(baseline, "branch baseline").get("backend_branch_pct")
        if isinstance(raw_b, bool) or not isinstance(raw_b, int | float):
            raise CoverageGateError("backend_branch_pct must be numeric")
        bp = float(raw_b)
        _need(0.0 < bp <= _PCT_MAX, "backend_branch_pct must be in (0, 100]")
        cb, nb = (
            _req_int(totals, "covered_branches", "totals"),
            _req_int(totals, "num_branches", "totals"),
        )
        _need(nb > 0, "backend totals.num_branches is 0")
        pct = (cb / nb) * _PCT_MAX
        op = ">=" if pct >= bp else "<"
        checks.append(
            GateCheck(
                "backend-branch",
                pct >= bp,
                f"backend-branch: {pct:.2f}% ({cb}/{nb}) {op} baseline {bp:.1f}%",
            )
        )
    ccov, cstmts, cuncov = 0, 0, []
    for p in sorted(bfiles):
        if is_ignored_path(p) or not p.startswith(CRITICAL_PREFIXES):
            continue
        summ = _req_dict(bfiles[p].get("summary"), f"backend file {p} missing summary")
        ccov += _req_int(summ, "covered_lines", p)
        cstmts += _req_int(summ, "num_statements", p)
        cuncov.extend(f"{p}:{ln}" for ln in _req_ints(bfiles[p], "missing_lines", p))
    checks.append(_ratio("backend-critical", ccov, cstmts, floors.critical, cuncov))
    if diff is not None:
        bstates = {
            p: (
                set(ex := _req_ints(bfiles[p], "executed_lines", p))
                | set(_req_ints(bfiles[p], "missing_lines", p)),
                set(ex),
            )
            for p in diff
            if p in bfiles
        }
        checks.append(
            _patch(
                "backend-patch",
                bstates,
                diff,
                _is_backend_src,
                floors.patch,
                branch_hints=_collect_backend_branch_hints(bfiles, diff),
            )
        )
    return checks


def _collect_web_branch_hints(
    wdata: Mapping[str, object],
    root: Path,
    diff: Mapping[str, set[int]],
) -> dict[str, list[str]]:
    hints: dict[str, list[str]] = {}
    for k, raw in wdata.items():
        rel = normalize_repo_path(k, root)
        changed = diff.get(rel)
        if not changed or not isinstance(raw, dict):
            continue
        bmap = raw.get("branchMap")
        bcounts = raw.get("b")
        if not isinstance(bmap, dict) or not isinstance(bcounts, dict):
            continue
        file_hints: list[str] = []
        for bid, meta in bmap.items():
            counts = bcounts.get(bid)
            if not isinstance(meta, dict) or not isinstance(counts, list):
                continue
            loc = meta.get("loc")
            start = loc.get("start") if isinstance(loc, dict) else None
            ln = start.get("line") if isinstance(start, dict) else None
            if not isinstance(ln, int) or isinstance(ln, bool) or ln not in changed:
                continue
            missed = [i for i, c in enumerate(counts) if isinstance(c, int) and c == 0]
            if missed:
                file_hints.append(f"{rel}:{ln} (uncovered branch arms {missed})")
        if file_hints:
            hints[rel] = sorted(set(file_hints))
    return hints


def _eval_web(
    web_json: Path, root: Path, diff: Mapping[str, set[int]] | None, patch_floor: float
) -> GateCheck:
    wdata = _load_json(web_json, "web coverage")
    _need(bool(wdata), "web coverage JSON contains no file entries")
    wstates: dict[str, tuple[set[int], set[int]]] = {}
    for k, raw in wdata.items():
        rel = normalize_repo_path(k, root)
        v = _req_dict(raw, "web coverage JSON contains invalid file entry")
        smap = _req_dict(v.get("statementMap"), f"web entry {rel} missing statementMap")
        counts = _req_dict(v.get("s"), f"web entry {rel} missing 's'")
        hits: dict[int, int] = {}
        for sid, loc in smap.items():
            st = _req_dict(
                _req_dict(loc, f"invalid statementMap in {rel}").get("start"),
                f"invalid statementMap in {rel}",
            )
            ln, hit = st.get("line"), counts.get(sid, 0)
            bad = isinstance(ln, bool) or not isinstance(ln, int)
            if bad or isinstance(hit, bool) or not isinstance(hit, int) or hit < 0:
                raise CoverageGateError(f"invalid statement line/hit in {rel}")
            hits[ln] = max(hits.get(ln, -1), hit)
        wstates[rel] = (set(hits), {ln for ln, cnt in hits.items() if cnt > 0})
    if diff is None:
        return GateCheck("web-patch", True, "web-patch: skipped (no --base provided)")
    return _patch(
        "web-patch",
        wstates,
        diff,
        _is_web_src,
        patch_floor,
        branch_hints=_collect_web_branch_hints(wdata, root, diff),
    )


def evaluate_local_patch_preview(
    *,
    root: Path,
    backend_json: Path,
    diff_lines: Mapping[str, set[int]],
    floor: float = 0.90,
) -> PatchCoveragePreview:
    """Compute non-blocking local PR patch coverage preview from partial coverage."""
    _need(0.0 < floor <= 1.0, f"floor must be in (0, 1], got {floor}")
    bdata = _load_json(backend_json, "backend coverage")
    raw_files = _req_dict(bdata.get("files"), "backend coverage missing 'files'")
    bfiles = {
        normalize_repo_path(k, root): _req_dict(v, "invalid backend entry")
        for k, v in raw_files.items()
    }
    branch_hints = _collect_backend_branch_hints(bfiles, diff_lines)
    ex_tot, cov_tot = 0, 0
    uncov: list[str] = []
    branches: list[str] = []
    unmeasured: list[str] = []
    for path in sorted(diff_lines):
        if not _is_backend_src(path):
            continue
        entry = bfiles.get(path)
        if entry is None:
            unmeasured.append(path)
            continue
        executed = set(_req_ints(entry, "executed_lines", path))
        missing = set(_req_ints(entry, "missing_lines", path))
        cex = diff_lines[path] & (executed | missing)
        if not cex:
            continue
        ccov = cex & executed
        ex_tot += len(cex)
        cov_tot += len(ccov)
        uncov.extend(f"{path}:{ln}" for ln in sorted(cex - ccov))
        branches.extend(branch_hints.get(path, ()))
    required = math.ceil(round(floor * ex_tot, 12)) if ex_tot > 0 else 0
    needed = max(0, required - cov_tot)
    return PatchCoveragePreview(
        name="backend-patch",
        executable_lines=ex_tot,
        covered_lines=cov_tot,
        floor=floor,
        lines_needed_for_floor=needed,
        uncovered_lines=tuple(uncov[:_MAX_UNCOV]),
        uncovered_branches=tuple(branches[:_MAX_UNCOV]),
        unmeasured_files=tuple(unmeasured[:_MAX_UNCOV]),
    )


def format_local_patch_preview(preview: PatchCoveragePreview) -> str:
    """Format a concise actionable warning for local affected patch coverage."""
    if preview.executable_lines == 0 and not preview.unmeasured_files:
        return (
            f"[patch-coverage-preview] n/a {preview.name}: "
            "0 executable backend lines in diff"
        )
    status = "WARN" if preview.below_floor else "OK"
    ratio = preview.ratio
    ratio_s = f"{ratio:.2%}" if ratio is not None else "n/a"
    op = "<" if (ratio is not None and ratio < preview.floor) else ">="
    delta = (
        f" (need >= {preview.lines_needed_for_floor} more line(s) for "
        f"{preview.floor:.0%} floor; local subset preview only)"
        if preview.lines_needed_for_floor > 0
        else " (local subset preview only)"
    )
    lines = [
        f"[patch-coverage-preview] {status} {preview.name}: "
        f"{ratio_s} ({preview.covered_lines}/{preview.executable_lines}) "
        f"{op} {preview.floor:.2%}{delta}"
    ]
    if preview.uncovered_lines:
        lines.append("[patch-coverage-preview]   uncovered lines:")
        lines.extend(f"    {item}" for item in preview.uncovered_lines)
    if preview.unmeasured_files:
        lines.append(
            "[patch-coverage-preview]   unmeasured changed files "
            "(not touched by local test subset):"
        )
        lines.extend(f"    {item}" for item in preview.unmeasured_files)
    if preview.uncovered_branches:
        lines.append("[patch-coverage-preview]   uncovered changed branches:")
        lines.extend(f"    {item}" for item in preview.uncovered_branches)
    return "\n".join(lines)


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
    _need(
        backend_json is not None or web_json is not None, "provide backend or web json"
    )
    for lbl, val in (
        ("--line-floor", floors.line),
        ("--critical-floor", floors.critical),
        ("--patch-floor", floors.patch),
    ):
        _need(0.0 < val <= 1.0, f"{lbl} must be in (0, 1], got {val}")
    diff = (
        diff_lines
        if diff_lines is not None
        else (collect_diff_lines(base, root) if base is not None else None)
    )
    checks: list[GateCheck] = []
    if backend_json is not None:
        checks.extend(_eval_backend(backend_json, root, branch_baseline, diff, floors))
    if web_json is not None:
        checks.append(_eval_web(web_json, root, diff, floors.patch))
    return GateReport(tuple(checks))


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint; exits 0 when all red lines pass, 1 on any failure."""
    p = argparse.ArgumentParser(description=__doc__)
    for f in ("--backend-json", "--web-json", "--branch-baseline"):
        p.add_argument(f, type=Path)
    p.add_argument("--base")
    p.add_argument(
        "--preview-patch",
        action="store_true",
        help="Emit non-blocking local PR patch coverage preview (always exits 0).",
    )
    for f in ("--line-floor", "--critical-floor", "--patch-floor"):
        p.add_argument(f, type=float, default=0.90)
    p.add_argument("--root", type=Path, default=Path.cwd())
    a = p.parse_args(argv)
    if a.preview_patch:
        try:
            if a.backend_json is None:
                raise CoverageGateError("--preview-patch requires --backend-json")
            diff = collect_working_tree_diff_lines(a.base, a.root.resolve())
            preview = evaluate_local_patch_preview(
                root=a.root.resolve(),
                backend_json=a.backend_json,
                diff_lines=diff,
                floor=a.patch_floor,
            )
        except CoverageGateError as err:
            print(f"[patch-coverage-preview] ERROR: {err}", file=sys.stderr)
            return 1
        print(format_local_patch_preview(preview))
        return 0
    try:
        rep = evaluate_gate(
            root=a.root.resolve(),
            backend_json=a.backend_json,
            web_json=a.web_json,
            branch_baseline=a.branch_baseline,
            base=a.base,
            floors=GateFloors(a.line_floor, a.critical_floor, a.patch_floor),
        )
    except CoverageGateError as err:
        print(f"[coverage-gate] ERROR: {err}", file=sys.stderr)
        return 1
    for c in rep.checks:
        print(f"[coverage-gate] {'PASS' if c.passed else 'FAIL'} {c.summary}")
        if c.uncovered:
            body = "\n".join(f"    {u}" for u in c.uncovered)
            print(f"[coverage-gate]   uncovered ({c.name}):\n{body}")
        extra_hints = tuple(h for h in c.hints if h not in c.uncovered)
        if extra_hints:
            body = "\n".join(f"    {h}" for h in extra_hints)
            print(f"[coverage-gate]   patch uncovered hint ({c.name}):\n{body}")
    return 0 if rep.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
