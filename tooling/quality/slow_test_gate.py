"""Duration budget, JUnit parsing, bounded collect, and PR slow-test reporting."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from tooling.quality.required_suite_evidence import EvidenceError, load_marker_dump

UNIT_THRESHOLD, INTEGRATION_THRESHOLD = 0.5, 5.0
_EXEMPT = frozenset({"slow", "capacity"})
_GIT = shutil.which("git") or "git"
_COLLECT_TIMEOUT = 120
_COLLECT_S = (
    "-m pytest --collect-only -q --import-mode=importlib"
    " -o addopts= -p no:cacheprovider"
)
_COLLECT_FLAGS = _COLLECT_S.split()


def threshold_for(path: str) -> float:
    """Return the path-fallback duration budget by test layer."""
    is_slow = "/tests/integration/" in path or "/tests/e2e/" in path
    return INTEGRATION_THRESHOLD if is_slow else UNIT_THRESHOLD


def function_of(case: str) -> str:
    """Reduce a case identity to its bare function identity."""
    return case.split("[", 1)[0]


def layer_budget(file: str, case: str, unit_fns: set[str], int_fns: set[str]) -> float:
    """Return case budget from markers first, then path fallback."""
    fn = function_of(case)
    if fn in unit_fns:
        return UNIT_THRESHOLD
    return INTEGRATION_THRESHOLD if fn in int_fns else threshold_for(file)


def normalize_case(raw: str) -> tuple[str, str] | None:
    """Normalize a collected node id to ``(file, case_identity)``."""
    head, _, param = raw.partition("[")
    fp, *rest = head.split("::")
    if not (fp.endswith(".py") and rest):
        return None
    return fp, ".".join(rest) + (f"[{param}" if param else "")


def parse_junit(paths: list[Path], root: Path) -> dict[str, dict[str, float]]:
    """Map repo-relative test file -> case identity -> max observed seconds."""
    durs: dict[str, dict[str, float]] = {}
    cache: dict[str, str | None] = {}
    for path in paths:
        for case in ET.parse(path).getroot().iter("testcase"):  # noqa: S314 - CI junit
            cls, nm, t_a = case.get("classname"), case.get("name"), case.get("time")
            if not (cls and nm and t_a is not None) or case.find("skipped") is not None:
                continue
            try:
                sec = float(t_a)
            except ValueError:
                continue
            if cls not in cache:
                ps = cls.split(".")
                cache[cls] = next(
                    (
                        str(p)
                        for i in range(len(ps), 0, -1)
                        if (root / (p := Path("/".join(ps[:i]) + ".py"))).is_file()
                    ),
                    None,
                )
            if (mod := cache[cls]) is None:
                continue
            pfx = len(Path(mod).with_suffix("").parts)
            cid = ".".join([*cls.split(".")[pfx:], nm])
            by = durs.setdefault(mod, {})
            by[cid] = max(by.get(cid, 0.0), sec)
    return durs


def collect_ids(
    changed_files: Sequence[str] | None,
    marker_expr: str | None = None,
    *,
    cwd: Path | None = None,
    tolerate_collection_errors: bool = False,
    extra_env: Mapping[str, str] | None = None,
) -> set[str]:
    """Collect raw node ids from pytest, optionally filtered by marker expr."""
    cmd = [sys.executable, *_COLLECT_FLAGS]
    if marker_expr is not None:
        cmd += ["-m", marker_expr]
    if tolerate_collection_errors:
        cmd.append("--continue-on-collection-errors")
    if changed_files:
        cmd += list(changed_files)
    env = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        **(extra_env or {}),
    }
    try:
        res = subprocess.run(  # noqa: S603 - fixed pytest invocation
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=_COLLECT_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SystemExit(f"collect-only timed out after {_COLLECT_TIMEOUT}s") from exc
    ok_codes = (0, 1, 2, 5) if tolerate_collection_errors else (0, 5)
    if res.returncode not in ok_codes:
        raise SystemExit(f"collect-only failed ({res.returncode}):\n{res.stderr}")
    return {
        ln
        for raw in res.stdout.splitlines()
        if (ln := raw.strip())
        and not ln.startswith(("=", "!", " "))
        and normalize_case(ln)
    }


def all_marked_functions(
    raw_all: set[str], raw_marked: set[str]
) -> set[tuple[str, str]]:
    """Return ``(file, function)`` pairs where every case carries the marker."""
    tot = Counter(
        (n[0], function_of(n[1])) for r in raw_all if (n := normalize_case(r))
    )
    mk = Counter(
        (n[0], function_of(n[1])) for r in raw_marked if (n := normalize_case(r))
    )
    return {k for k, cnt in tot.items() if mk[k] == cnt}


def _load_markers(
    root: Path, markers: Path | None, changed: Sequence[str] = ()
) -> tuple[set[tuple[str, str]], dict[str, dict[str, set[str]]]]:
    by_tag: dict[str, dict[str, set[str]]] = {"unit": {}, "integration": {}}
    if markers is None:
        raw_all = collect_ids(changed, cwd=root)
        sets = {
            "ex": collect_ids(changed, "slow or capacity", cwd=root),
            "unit": collect_ids(changed, "unit", cwd=root),
            "integration": collect_ids(changed, "integration", cwd=root),
        }
    else:
        dump = load_marker_dump(markers if markers.is_absolute() else root / markers)
        raw_all = set(dump)
        sets = {
            "ex": {n for n, ms in dump.items() if _EXEMPT & set(ms)},
            "unit": {n for n, ms in dump.items() if "unit" in ms},
            "integration": {n for n, ms in dump.items() if "integration" in ms},
        }
    for tag, bkt in by_tag.items():
        for f, fn in all_marked_functions(raw_all, sets[tag]):
            bkt.setdefault(f, set()).add(fn)
    return all_marked_functions(raw_all, sets["ex"]), by_tag


def _git(root: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git command
        [_GIT, *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout


def _evaluate(root: Path, junit_glob: str, base: str, *, markers: Path | None) -> int:
    mb = _git(root, "merge-base", base, "HEAD").strip()
    diff = _git(root, "diff", "--name-only", "--diff-filter=AMCR", f"{mb}..HEAD")
    changed = {
        p
        for p in diff.splitlines()
        if p.endswith(".py") and "/tests/" in p and (root / p).is_file()
    }
    if not changed:
        print("[slow-test-gate] no changed test files; pass")
        return 0
    if not (junits := sorted(root.glob(junit_glob))):
        print(f"[slow-test-gate] FAIL: no junit XML matches {junit_glob}")
        return 1
    durs = parse_junit(junits, root)
    exempt, bt = _load_markers(root, markers, sorted(changed))
    bad = []
    for p in sorted(changed):
        uf, if_ = bt["unit"].get(p, set()), bt["integration"].get(p, set())
        for c, sec in sorted(durs.get(p, {}).items()):
            if (p, function_of(c)) not in exempt and sec > (
                b := layer_budget(p, c, uf, if_)
            ):
                bad.append((sec, b, f"{p}::{c}"))
    if not bad:
        print(f"[slow-test-gate] {len(changed)} test file(s) within budget; pass")
        return 0
    print(f"[slow-test-gate] {len(bad)} test case(s) exceeded budget:")
    for sec, b, node in sorted(bad, reverse=True):
        print(f"  {sec:.2f}s > {b:.1f}s - {node}")
    return 1


def main(argv: list[str] | None = None) -> int:
    """Report changed-file tests exceeding budgets (``--report`` exits 0)."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--junit-glob", required=True)
    p.add_argument("--base", default="origin/main")
    p.add_argument("--root", default=".")
    p.add_argument("--markers", type=Path, default=None)
    p.add_argument("--report", action="store_true")
    a = p.parse_args(argv)
    errs = (
        SystemExit,
        EvidenceError,
        ET.ParseError,
        OSError,
        subprocess.SubprocessError,
    )
    try:
        code = _evaluate(Path(a.root), a.junit_glob, a.base, markers=a.markers)
    except errs as err:
        if not a.report:
            raise
        print(f"[slow-test-report] analysis unavailable: {err!r}")
        return 0
    if code != 0 and a.report:
        print("[slow-test-report] advisory findings only; does not block merge (#340).")
        return 0
    return code


if __name__ == "__main__":
    raise SystemExit(main())
