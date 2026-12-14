"""
Fail-closed proof that required suites executed exactly once in shards.

Replaces blind re-execution of deduplicated suites (#350): the pit-marked
suite and the OpenAPI conformance file keep their CI guarantee by proving
that every required nodeid was selected exactly once by the shards and every
selected lane produced a matching junit report. The required set comes from
an UNFILTERED live marker collection, so a pit-marked test that also carries
snapshot/sandbox_live/capacity cannot silently fall out of the proof.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


class EvidenceError(ValueError):
    """Required-suite evidence is missing, duplicated or inconsistent."""


def load_marker_dump(path: Path) -> dict[str, list[str]]:
    """Load a pre-collected marker dump; malformed files fail closed (#538)."""
    try:
        dump = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise EvidenceError(f"marker dump unreadable: {error}") from error
    if not isinstance(dump, dict) or not all(
        isinstance(nodeid, str)
        and isinstance(markers, list)
        and all(isinstance(marker, str) for marker in markers)
        for nodeid, markers in dump.items()
    ):
        raise EvidenceError("marker dump is not a {nodeid: [str]} mapping")
    return dump


def collect_marker_dump(dump_path: Path) -> dict[str, list[str]]:
    """Collect the unfiltered marker dump for this working tree (#350 P2)."""
    environment = {
        **os.environ,
        "PYTHONPATH": str(_REPO_ROOT),
        "MARKER_DUMP": str(dump_path),
        # 与 task pit / 分片 runner 同语义：收集期 fred/tushare 的 skipif
        # 会立刻读 keyring，宿主后端在 CI 不可用（#350 评审 P2）。
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=",
            "--import-mode=importlib",
            "-p",
            "tooling.quality.pytest_marker_dump",
            "--collect-only",
            "-q",
            "--no-header",
        ],
        cwd=_REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if proc.returncode != 0 or not dump_path.is_file():
        detail = f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
        raise EvidenceError(f"unfiltered marker collection failed:\n{detail}")
    return json.loads(dump_path.read_text(encoding="utf-8"))


def required_from_dump(
    dump: dict[str, list[str]],
    *,
    pit_marker: bool,
    path: str | None = None,
    paths: Sequence[str] = (),
) -> list[str]:
    """
    Derive the required nodeids, validating every selector independently.

    A requested selector that matches nothing is a disappeared required suite
    (#350 评审 P1)——union 的另一侧非空不能掩盖它。
    """
    parts: list[list[str]] = []
    if pit_marker:
        pit = [nodeid for nodeid, markers in dump.items() if "pit" in markers]
        if not pit:
            raise EvidenceError("pit selector matched no collected test")
        parts.append(pit)
    all_paths: list[str] = []
    if path is not None:
        all_paths.append(path)
    all_paths.extend(paths)
    for selector_path in all_paths:
        by_path = [nodeid for nodeid in dump if nodeid.startswith(selector_path + "::")]
        if not by_path:
            raise EvidenceError(
                f"path selector matched no collected test: {selector_path}"
            )
        parts.append(by_path)
    if not parts:
        raise EvidenceError("no selector was requested")
    return list(dict.fromkeys(nodeid for part in parts for nodeid in part))


def _glob(pattern: str) -> list[Path]:
    """Glob with the base anchored at the first wildcard-free prefix."""
    parts = Path(pattern).parts
    base: list[str] = []
    rest: list[str] = []
    for part in parts:
        if rest or any(ch in part for ch in "*?["):
            rest.append(part)
        else:
            base.append(part)
    if not rest:
        raise EvidenceError(f"pattern has no wildcard component: {pattern}")
    root = Path(*base) if base else Path.cwd()
    return sorted(root.glob(str(Path(*rest))))


def _selected_counts(pattern: str) -> Counter[str]:
    paths = _glob(pattern)
    if not paths:
        raise EvidenceError(f"no selection artifacts match {pattern}")
    counts: Counter[str] = Counter()
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line:
                counts[line] += 1
    return counts


def _nodeid_to_junit_key(nodeid: str) -> tuple[str, str]:
    """Mirror pytest's JUnit classname/name mangling for exact case matching."""
    head, sep, params = nodeid.partition("[")
    names = head.split("::")
    names[0] = names[0].removesuffix(".py").replace("/", ".")
    names[-1] += sep + params
    return ".".join(names[:-1]), names[-1]


def _record_lane_junit(
    lane: str,
    junit_path: Path,
    expected: int,
    outcomes: dict[tuple[str, str], list[str]],
) -> None:
    root = ET.parse(junit_path).getroot()  # noqa: S314 - junit 来自本仓 CI 工件
    suites = list(root.iter("testsuite"))
    total = sum(int(suite.get("tests", 0)) for suite in suites)
    errors = sum(int(suite.get("errors", 0)) for suite in suites)
    failures = sum(int(suite.get("failures", 0)) for suite in suites)
    header_skipped = sum(int(suite.get("skipped", 0)) for suite in suites)
    if errors:
        raise EvidenceError(f"lane {lane} junit reports {errors} collection errors")
    if failures:
        raise EvidenceError(f"lane {lane} junit reports {failures} test failures")
    if total != expected:
        raise EvidenceError(
            f"lane {lane} junit records {total} tests but {expected} were selected"
        )
    actual_skipped = 0
    for case in root.iter("testcase"):
        status = _testcase_status(case)
        if status == "skipped":
            actual_skipped += 1
        outcomes.setdefault(
            (case.get("classname", ""), case.get("name", "")), []
        ).append(status)
    if header_skipped != actual_skipped:
        raise EvidenceError(
            f"lane {lane} junit skipped header ({header_skipped}) disagrees with "
            f"skipped testcases ({actual_skipped})"
        )


def _testcase_status(case: ET.Element) -> str:
    if case.find("error") is not None:
        return "error"
    if case.find("failure") is not None:
        return "failure"
    if case.find("skipped") is not None:
        return "skipped"
    return "passed"


def _verify_junit_matches_selection(
    junit_pattern: str, nodes_pattern: str
) -> dict[tuple[str, str], list[str]]:
    """
    Verify shard JUnit integrity and return per-case outcomes across lanes.

    Shared shards may contain unrelated platform/token-gated ``skipif`` tests,
    so suite-level checks verify header/element consistency and fail closed on
    any collection error or test failure, while per-case outcomes let
    ``run_checks`` enforce zero skips/failures for every required nodeid.
    """
    junit_paths = _glob(junit_pattern)
    if not junit_paths:
        raise EvidenceError(f"no junit artifacts match {junit_pattern}")
    nodes_paths = _glob(nodes_pattern)
    junit_by_lane = {
        p.name.removeprefix("junit-").removesuffix(".xml"): p for p in junit_paths
    }
    nodes_by_lane = {
        p.name.removeprefix("nodes-").removesuffix(".txt"): p for p in nodes_paths
    }
    outcomes: dict[tuple[str, str], list[str]] = {}
    for lane, nodes_path in nodes_by_lane.items():
        junit_path = junit_by_lane.get(lane)
        if junit_path is None:
            raise EvidenceError(f"lane {lane} has selection but no junit report")
        expected = sum(
            1 for line in nodes_path.read_text(encoding="utf-8").splitlines() if line
        )
        _record_lane_junit(lane, junit_path, expected, outcomes)
    return outcomes


def _verify_required_outcomes(
    required: list[str], outcomes: dict[tuple[str, str], list[str]]
) -> None:
    buckets: dict[str, list[str]] = {
        "missing from junit evidence": [],
        "required test(s) skipped in junit": [],
        "required test(s) failed/errored in junit": [],
    }
    for nodeid in required:
        case_outcomes = outcomes.get(_nodeid_to_junit_key(nodeid))
        if not case_outcomes:
            buckets["missing from junit evidence"].append(nodeid)
        elif "skipped" in case_outcomes:
            buckets["required test(s) skipped in junit"].append(nodeid)
        elif any(status != "passed" for status in case_outcomes):
            buckets["required test(s) failed/errored in junit"].append(nodeid)

    details: list[str] = []
    for label, items in buckets.items():
        if items:
            details.append(f"{label} ({len(items)}):")
            details.extend(f"  {nodeid}" for nodeid in items[:20])
    if details:
        raise EvidenceError("\n".join(details))


def run_checks(
    required: list[str],
    *,
    nodes_glob: str,
    junit_glob: str,
) -> dict[str, object]:
    """Prove the required suite executed and passed exactly once; raise on any gap."""
    selected = _selected_counts(nodes_glob)
    outcomes = _verify_junit_matches_selection(junit_glob, nodes_glob)

    missing = [nodeid for nodeid in required if selected[nodeid] == 0]
    duplicated = [nodeid for nodeid in required if selected[nodeid] > 1]
    if missing or duplicated:
        details = []
        if missing:
            details.append(f"missing from shard selection ({len(missing)}):")
            details.extend(f"  {nodeid}" for nodeid in missing[:20])
        if duplicated:
            details.append(f"duplicated across shard selection ({len(duplicated)}):")
            details.extend(f"  {nodeid}" for nodeid in duplicated[:20])
        raise EvidenceError("\n".join(details))

    _verify_required_outcomes(required, outcomes)

    return {
        "required": len(required),
        "selection": "exactly-once",
        "junit": "lanes-consistent",
    }


def main(argv: list[str] | None = None) -> int:
    """Collect markers live or from the parallel dump job, then verify fail-closed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes-glob")
    parser.add_argument("--junit-glob")
    # #538 串行 PIT 并行化：marker 收集可由独立并行 job 预先产出
    # （--dump-to），合并 job 用 --markers 复用，收集不再坐在关键路径尾部。
    parser.add_argument("--dump-to", type=Path)
    parser.add_argument("--markers", type=Path)
    selectors = parser.add_argument_group("required suite selectors (union)")
    selectors.add_argument("--pit-marker", action="store_true")
    selectors.add_argument("--path", action="append", default=[])
    args = parser.parse_args(argv)
    if args.dump_to:
        if args.nodes_glob or args.junit_glob or args.markers:
            parser.error("--dump-to runs alone")
        args.dump_to.parent.mkdir(parents=True, exist_ok=True)
        dump = collect_marker_dump(args.dump_to)
        sys.stdout.write(json.dumps({"dumped": len(dump)}) + "\n")
        return 0
    if not (args.pit_marker or args.path):
        parser.error("at least one selector (--pit-marker or --path) is required")
    if not (args.nodes_glob and args.junit_glob):
        parser.error("--nodes-glob and --junit-glob are required for verification")

    if args.markers is not None:
        dump = load_marker_dump(args.markers)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            dump = collect_marker_dump(Path(tmp) / "markers.json")
    required = required_from_dump(dump, pit_marker=args.pit_marker, paths=args.path)
    result = run_checks(
        required, nodes_glob=args.nodes_glob, junit_glob=args.junit_glob
    )
    result["suites"] = [
        *(["pit"] if args.pit_marker else []),
        *args.path,
    ]
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except EvidenceError as error:
        sys.stderr.write(f"required-suite evidence failed: {error}\n")
        raise SystemExit(1) from error
