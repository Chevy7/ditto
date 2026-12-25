"""Fail-closed proof that required suites executed and passed exactly once."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from tooling.quality.test_selection import CONTRACT_CONFORMANCE_FILES

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PYTEST_NO_TESTS = 5
_DUMP_ARGS_S = (
    "-m pytest -o addopts= --import-mode=importlib -p no:cacheprovider"
    " -p tooling.quality.pytest_inventory --collect-only -q --no-header"
)
_DUMP_ARGS = _DUMP_ARGS_S.split()


class EvidenceError(ValueError):
    """Required-suite evidence is missing, duplicated, skipped, or inconsistent."""


@dataclass(frozen=True)
class JUnitReport:
    """Validated summary and per-testcase outcome map of a single JUnit XML report."""

    tests: int
    passed: int
    skipped: int
    failures: int
    errors: int
    outcomes: dict[tuple[str, str], list[str]]
    files: frozenset[str] = frozenset()


def load_marker_dump(path: Path) -> dict[str, list[str]]:
    """Load a pre-collected marker dump; malformed files fail closed."""
    try:
        dump = json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise EvidenceError(f"marker dump unreadable: {err}") from err
    ok = isinstance(dump, dict) and all(
        isinstance(k, str)
        and bool(k.strip())
        and isinstance(v, list)
        and all(isinstance(m, str) and bool(m.strip()) for m in v)
        for k, v in dump.items()
    )
    if not ok:
        raise EvidenceError("marker dump is not a {nodeid: [str]} mapping")
    return dump


def collect_marker_dump(
    dump_path: Path,
    *,
    target_paths: Sequence[str] = (),
    root: Path = _REPO_ROOT,
    env: Mapping[str, str] | None = None,
) -> dict[str, list[str]]:
    """Collect the unfiltered marker dump (or scoped target paths) for ``root``."""
    src_env = os.environ if env is None else env
    py_paths = [str(root), str(_REPO_ROOT)]
    if existing_py := src_env.get("PYTHONPATH"):
        py_paths.append(existing_py)
    run_env = {
        **src_env,
        "PYTHONPATH": os.pathsep.join(dict.fromkeys(py_paths)),
        "MARKER_DUMP": str(dump_path),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    cmd = [sys.executable, *_DUMP_ARGS, *target_paths]
    proc = subprocess.run(  # noqa: S603 - fixed pytest invocation
        cmd,
        cwd=root,
        env=run_env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if target_paths and proc.returncode == _PYTEST_NO_TESTS:
        dump_path.parent.mkdir(parents=True, exist_ok=True)
        dump_path.write_text("{}\n", encoding="utf-8")
        return {}
    if proc.returncode != 0 or not dump_path.is_file():
        tail = f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
        raise EvidenceError(f"unfiltered marker collection failed:\n{tail}")
    return load_marker_dump(dump_path)


def required_from_dump(
    dump: dict[str, list[str]],
    *,
    pit_marker: bool = False,
    markers: Sequence[str] = (),
    path: str | None = None,
    paths: Sequence[str] = (),
) -> list[str]:
    """Derive required nodeids, validating every selector independently."""
    parts: list[list[str]] = []
    all_markers = list(dict.fromkeys([*(["pit"] if pit_marker else []), *markers]))
    for marker in all_markers:
        if not marker.strip():
            raise EvidenceError("marker selector must be non-empty")
        if not (by_marker := [n for n, ms in dump.items() if marker in ms]):
            raise EvidenceError(f"{marker} selector matched no collected test")
        parts.append(by_marker)
    for sel in ([path] if path is not None else []) + list(paths):
        if not sel.strip():
            raise EvidenceError("path selector must be non-empty")
        if not (by_path := [n for n in dump if n.startswith(sel + "::")]):
            raise EvidenceError(f"path selector matched no collected test: {sel}")
        parts.append(by_path)
    if not parts:
        raise EvidenceError("no selector was requested")
    return list(dict.fromkeys(n for part in parts for n in part))


def _glob(pattern: str) -> list[Path]:
    base, rest = [], []
    for part in Path(pattern).parts:
        (rest if rest or any(c in part for c in "*?[") else base).append(part)
    if not rest:
        raise EvidenceError(f"pattern has no wildcard component: {pattern}")
    return sorted((Path(*base) if base else Path.cwd()).glob(str(Path(*rest))))


def _jkey(nodeid: str) -> tuple[str, str]:
    head, sep, params = nodeid.partition("[")
    names = head.split("::")
    names[0] = names[0].removesuffix(".py").replace("/", ".")
    names[-1] += sep + params
    return ".".join(names[:-1]), names[-1]


def file_path_to_junit_prefix(path: str) -> str:
    """Convert a repo-relative Python test file path to its JUnit classname prefix."""
    return path.removesuffix(".py").replace("/", ".")


def _parse_int_attr(suite: ET.Element, key: str, *, required: bool = False) -> int:
    raw = suite.get(key)
    if raw is None:
        if required:
            raise EvidenceError(f"junit testsuite missing required attribute {key!r}")
        return 0
    try:
        value = int(raw)
    except ValueError as err:
        raise EvidenceError(f"junit testsuite invalid {key}={raw!r}") from err
    if value < 0:
        raise EvidenceError(f"junit testsuite negative {key}={value}")
    return value


def _matches_prefix(classname: str, prefix: str) -> bool:
    return classname == prefix or classname.startswith(prefix + ".")


def _parse_junit_suites(
    path: Path, prefix: str
) -> tuple[ET.Element, int, int, int, int]:
    try:
        raw_text = path.read_text("utf-8")
    except OSError as err:
        raise EvidenceError(f"{prefix}junit report unreadable ({path}): {err}") from err
    try:
        root = ET.fromstring(raw_text)  # noqa: S314 - internal test junit artifact
    except ET.ParseError as err:
        raise EvidenceError(f"{prefix}junit report malformed ({path}): {err}") from err

    suites = list(root.iter("testsuite"))
    if not suites:
        raise EvidenceError(f"{prefix}junit report contains no <testsuite> ({path})")

    tot = sum(_parse_int_attr(s, "tests", required=True) for s in suites)
    errs = sum(_parse_int_attr(s, "errors") for s in suites)
    fails = sum(_parse_int_attr(s, "failures") for s in suites)
    hskip = sum(_parse_int_attr(s, "skipped") for s in suites)
    return root, tot, errs, fails, hskip


def _load_junit_headers(
    path: Path, prefix: str, expected_tests: int | None
) -> tuple[ET.Element, int, int]:
    root, tot, errs, fails, hskip = _parse_junit_suites(path, prefix)
    if expected_tests is not None and tot != expected_tests:
        msg = f"{prefix}junit invalid ({tot}/{expected_tests}, e={errs}, f={fails})"
        raise EvidenceError(msg)
    if errs or fails:
        msg = f"{prefix}junit invalid (tests={tot}, e={errs}, f={fails})"
        raise EvidenceError(msg)
    if tot == 0:
        raise EvidenceError(f"{prefix}empty junit report (tests=0)")
    return root, tot, hskip


def _collect_junit_cases(
    root: ET.Element, disallow_skipped_class_prefixes: Sequence[str]
) -> tuple[dict[tuple[str, str], list[str]], dict[str, int], list[str], frozenset[str]]:
    outcomes: dict[tuple[str, str], list[str]] = {}
    counts = {"total": 0, "passed": 0, "skipped": 0, "failure": 0, "error": 0}
    mandatory_skipped: list[str] = []
    passed_files: set[str] = set()
    tags = ("error", "failure", "skipped")
    for case in root.iter("testcase"):
        counts["total"] += 1
        status = next((t for t in tags if case.find(t) is not None), "passed")
        counts[status] += 1
        classname = case.get("classname", "")
        name = case.get("name", "")
        outcomes.setdefault((classname, name), []).append(status)
        if status == "passed" and (raw_file := case.get("file")):
            passed_files.add(raw_file.replace("\\", "/"))
        if status == "skipped" and any(
            _matches_prefix(classname, pfx) for pfx in disallow_skipped_class_prefixes
        ):
            mandatory_skipped.append(f"{classname}::{name}")
    return outcomes, counts, mandatory_skipped, frozenset(passed_files)


def missing_required_files(
    reports: Sequence[JUnitReport],
    required_files: Sequence[str],
) -> list[str]:
    """Return repo-relative test files with 0 passed testcases across ``reports``."""
    passed_classes = {
        classname
        for report in reports
        for (classname, _name), statuses in report.outcomes.items()
        if "passed" in statuses
    }
    passed_files = {path for report in reports for path in report.files}
    missing: list[str] = []
    for req_file in required_files:
        prefix = file_path_to_junit_prefix(req_file)
        if req_file in passed_files or any(
            _matches_prefix(classname, prefix) for classname in passed_classes
        ):
            continue
        missing.append(req_file)
    return missing


def missing_class_prefixes(
    reports: Sequence[JUnitReport],
    required_prefixes: Sequence[str],
) -> list[str]:
    """Return JUnit class prefixes that had 0 passed testcases across ``reports``."""
    passed_classes = {
        classname
        for report in reports
        for (classname, _name), statuses in report.outcomes.items()
        if "passed" in statuses
    }
    return [
        pfx
        for pfx in required_prefixes
        if not any(_matches_prefix(classname, pfx) for classname in passed_classes)
    ]


def verify_junit_report(
    path: Path,
    *,
    label: str = "",
    expected_tests: int | None = None,
    allow_skips: bool = True,
    disallow_skipped_class_prefixes: Sequence[str] = (),
    disallow_duplicate_cases: bool = False,
    require_non_empty_passed: bool = True,
) -> JUnitReport:
    """Strictly validate a single JUnit XML report, failing closed on empty/skip/dup."""
    prefix = f"{label}: " if label else ""
    root, tot, hskip = _load_junit_headers(path, prefix, expected_tests)
    outcomes, counts, mandatory_skipped, passed_files = _collect_junit_cases(
        root, disallow_skipped_class_prefixes
    )
    actual_cases, actual_passed = counts["total"], counts["passed"]
    actual_skipped = counts["skipped"]
    actual_failed, actual_errored = counts["failure"], counts["error"]

    if actual_cases != tot:
        raise EvidenceError(
            f"{prefix}junit header tests ({tot}) != testcase count ({actual_cases})"
        )
    if actual_failed or actual_errored:
        raise EvidenceError(
            f"{prefix}junit has failed/errored cases "
            f"(f={actual_failed}, e={actual_errored})"
        )
    if hskip != actual_skipped:
        raise EvidenceError(
            f"{prefix}skipped header ({hskip}) != cases ({actual_skipped})"
        )
    if not allow_skips and actual_skipped > 0:
        raise EvidenceError(
            f"{prefix}required suite has {actual_skipped} skipped test(s)"
        )
    if mandatory_skipped:
        joined = ", ".join(mandatory_skipped[:10])
        raise EvidenceError(f"{prefix}mandatory test(s) skipped in junit: {joined}")
    if require_non_empty_passed and actual_passed == 0:
        raise EvidenceError(f"{prefix}junit report has passed == 0 (all skipped)")
    if disallow_duplicate_cases:
        dups = [f"{k[0]}::{k[1]}" for k, sts in outcomes.items() if len(sts) > 1]
        if dups:
            joined_dups = ", ".join(dups[:10])
            raise EvidenceError(
                f"{prefix}duplicate testcase(s) in junit: {joined_dups}"
            )
    return JUnitReport(
        tests=actual_cases,
        passed=actual_passed,
        skipped=actual_skipped,
        failures=actual_failed,
        errors=actual_errored,
        outcomes=outcomes,
        files=passed_files,
    )


def verify_empty_junit_report(path: Path, *, label: str = "") -> None:
    """Validate that a pytest exit-5 JUnit report genuinely recorded 0 tests/errors."""
    prefix = f"{label}: " if label else ""
    root, tot, errs, fails, hskip = _parse_junit_suites(path, prefix)
    cases = list(root.iter("testcase"))
    if tot != 0 or errs != 0 or fails != 0 or hskip != 0 or cases:
        raise EvidenceError(
            f"{prefix}expected empty junit report (0 tests), got "
            f"tests={tot}, cases={len(cases)}, e={errs}, f={fails}, s={hskip}"
        )


def _verify_junit(junit_pat: str, nodes_pat: str) -> dict[tuple[str, str], list[str]]:
    junits, nodes = _glob(junit_pat), _glob(nodes_pat)
    if not junits:
        raise EvidenceError(f"no junit artifacts match {junit_pat}")
    jmap = {p.name.removeprefix("junit-").removesuffix(".xml"): p for p in junits}
    outcomes: dict[tuple[str, str], list[str]] = {}
    for np in nodes:
        lane = np.name.removeprefix("nodes-").removesuffix(".txt")
        if (jp := jmap.get(lane)) is None:
            raise EvidenceError(f"lane {lane} has selection but no junit report")
        exp = sum(1 for ln in np.read_text("utf-8").splitlines() if ln)
        report = verify_junit_report(
            jp,
            label=f"lane {lane}",
            expected_tests=exp,
            allow_skips=True,
            require_non_empty_passed=False,
        )
        for key, statuses in report.outcomes.items():
            outcomes.setdefault(key, []).extend(statuses)
    return outcomes


def _check_buckets(buckets: dict[str, list[str]]) -> None:
    if any(buckets.values()):
        msg = "\n".join(
            f"{k} ({len(v)}):\n" + "\n".join(f"  {n}" for n in v[:20])
            for k, v in buckets.items()
            if v
        )
        raise EvidenceError(msg)


def _check_required_outcomes(
    required: list[str], outcomes: dict[tuple[str, str], list[str]]
) -> None:
    miss = [n for n in required if not outcomes.get(_jkey(n))]
    dups = [n for n in required if len(outcomes.get(_jkey(n)) or ()) > 1]
    skip = [n for n in required if "skipped" in (outcomes.get(_jkey(n)) or ())]
    fail = [
        n
        for n in required
        if (o := outcomes.get(_jkey(n)))
        and "skipped" not in o
        and any(s != "passed" for s in o)
    ]
    _check_buckets(
        {
            "missing from junit evidence": miss,
            "required test(s) duplicated in junit": dups,
            "required test(s) skipped in junit": skip,
            "required test(s) failed/errored in junit": fail,
        }
    )


def run_checks(
    required: list[str], *, nodes_glob: str, junit_glob: str
) -> dict[str, object]:
    """Prove every required nodeid ran and passed exactly once across shards."""
    if not (node_paths := _glob(nodes_glob)):
        raise EvidenceError(f"no selection artifacts match {nodes_glob}")
    sel = Counter(
        ln for p in node_paths for ln in p.read_text("utf-8").splitlines() if ln
    )
    out = _verify_junit(junit_glob, nodes_glob)
    _check_buckets(
        {
            "missing from shard selection": [n for n in required if sel[n] == 0],
            "duplicated across shard selection": [n for n in required if sel[n] > 1],
        }
    )
    _check_required_outcomes(required, out)
    return {
        "required": len(required),
        "selection": "exactly-once",
        "junit": "lanes-consistent",
    }


def _merge_outcomes(
    reports: Sequence[JUnitReport],
) -> dict[tuple[str, str], list[str]]:
    combined: dict[tuple[str, str], list[str]] = {}
    for report in reports:
        for key, statuses in report.outcomes.items():
            combined.setdefault(key, []).extend(statuses)
    return combined


def verified_passed_nodeids(
    report: JUnitReport, candidate_nodeids: Sequence[str]
) -> set[str]:
    """Return nodeids proven passed exactly once (never skipped/failed/duplicated)."""
    passed: set[str] = set()
    for nodeid in candidate_nodeids:
        statuses = report.outcomes.get(_jkey(nodeid))
        if statuses == ["passed"]:
            passed.add(nodeid)
    return passed


def compute_remaining_required_nodes(
    required_nodeids: Sequence[str],
    passed_reports: Sequence[JUnitReport],
) -> list[str]:
    r"""Compute Required \ VerifiedPassedInCurrentRun without dropping skips/dups."""
    combined = _merge_outcomes(passed_reports)
    return [n for n in required_nodeids if combined.get(_jkey(n)) != ["passed"]]


def check_no_disqualified_required_nodes(
    required_nodeids: Sequence[str],
    passed_reports: Sequence[JUnitReport],
) -> None:
    """Fail fast if any required nodeid was skipped, failed, or duplicated already."""
    combined = _merge_outcomes(passed_reports)
    skip = [n for n in required_nodeids if "skipped" in (combined.get(_jkey(n)) or ())]
    dups = [n for n in required_nodeids if len(combined.get(_jkey(n)) or ()) > 1]
    fail = [
        n
        for n in required_nodeids
        if (o := combined.get(_jkey(n)))
        and "skipped" not in o
        and any(s != "passed" for s in o)
    ]
    _check_buckets(
        {
            "required test(s) duplicated in junit": dups,
            "required test(s) skipped in junit": skip,
            "required test(s) failed/errored in junit": fail,
        }
    )


def verify_combined_required_suite_evidence(
    required_nodeids: Sequence[str],
    reports: Sequence[JUnitReport],
) -> dict[str, object]:
    """Verify every required nodeid passed exactly once across combined reports."""
    if not required_nodeids:
        raise EvidenceError("required nodeid set is empty")
    if not reports:
        raise EvidenceError("no junit reports provided for required suite verification")
    _check_required_outcomes(list(required_nodeids), _merge_outcomes(reports))
    return {
        "required": len(required_nodeids),
        "selection": "combined-junit",
        "junit": "passed-zero-skips",
    }


def run_junit_file_checks(
    required: list[str], *, junit_file: Path
) -> dict[str, object]:
    """Prove every required nodeid ran and passed exactly once in a standalone JUnit."""
    report = verify_junit_report(
        junit_file,
        label=junit_file.name,
        allow_skips=False,
        disallow_duplicate_cases=False,
    )
    _check_required_outcomes(required, report.outcomes)
    return {
        "required": len(required),
        "selection": "standalone-junit",
        "junit": "passed-zero-skips",
    }


def _validate_cli_args(
    p: argparse.ArgumentParser, a: argparse.Namespace
) -> tuple[list[str], list[str], bool]:
    if any(not m.strip() for m in a.marker):
        p.error("--marker must be non-empty")
    if any(not sel.strip() for sel in a.path):
        p.error("--path must be non-empty")
    all_markers = list(dict.fromkeys([*(["pit"] if a.pit_marker else []), *a.marker]))
    all_paths = list(
        dict.fromkeys(
            [
                *(CONTRACT_CONFORMANCE_FILES if a.contract_conformance else ()),
                *a.path,
            ]
        )
    )
    if not (all_markers or all_paths):
        p.error(
            "at least one selector (--pit-marker, --marker, --contract-conformance, "
            "or --path) is required"
        )
    shard_mode = bool(a.nodes_glob or a.junit_glob)
    file_mode = a.junit_file is not None
    if shard_mode == file_mode or (shard_mode and not (a.nodes_glob and a.junit_glob)):
        p.error("specify either (--nodes-glob and --junit-glob) or --junit-file")
    return all_markers, all_paths, file_mode


def main(argv: list[str] | None = None) -> int:
    """Collect markers live or from ``--markers``, then verify fail-closed."""
    p = argparse.ArgumentParser(description=__doc__)
    for f in ("--nodes-glob", "--junit-glob"):
        p.add_argument(f)
    for f in ("--dump-to", "--markers", "--junit-file"):
        p.add_argument(f, type=Path)
    p.add_argument("--pit-marker", action="store_true")
    p.add_argument("--contract-conformance", action="store_true")
    p.add_argument("--marker", action="append", default=[])
    p.add_argument("--path", action="append", default=[])
    a = p.parse_args(argv)
    if a.dump_to:
        extra = (
            a.nodes_glob,
            a.junit_glob,
            a.junit_file,
            a.markers,
            a.pit_marker,
            a.contract_conformance,
            a.marker,
            a.path,
        )
        if any(extra):
            p.error("--dump-to runs alone")
        a.dump_to.parent.mkdir(parents=True, exist_ok=True)
        n = len(collect_marker_dump(a.dump_to))
        sys.stdout.write(json.dumps({"dumped": n}) + "\n")
        return 0
    all_markers, all_paths, file_mode = _validate_cli_args(p, a)
    if a.markers is not None:
        dump = load_marker_dump(a.markers)
    else:
        with tempfile.TemporaryDirectory() as td:
            scoped = () if all_markers else tuple(all_paths)
            dump = collect_marker_dump(Path(td) / "markers.json", target_paths=scoped)
    req = required_from_dump(dump, markers=all_markers, paths=all_paths)
    if file_mode:
        res = run_junit_file_checks(req, junit_file=a.junit_file)
    else:
        res = run_checks(req, nodes_glob=a.nodes_glob, junit_glob=a.junit_glob)
    res["suites"] = [*all_markers, *all_paths]
    sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except EvidenceError as err:
        sys.stderr.write(f"required-suite evidence failed: {err}\n")
        raise SystemExit(1) from err
