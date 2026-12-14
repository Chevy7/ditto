"""Fail-closed proof that required suites executed and passed exactly once in shards."""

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
_DUMP_ARGS_S = (
    "-m pytest -o addopts= --import-mode=importlib"
    " -p tooling.quality.pytest_inventory --collect-only -q --no-header"
)
_DUMP_ARGS = _DUMP_ARGS_S.split()


class EvidenceError(ValueError):
    """Required-suite evidence is missing, duplicated, skipped, or inconsistent."""


def load_marker_dump(path: Path) -> dict[str, list[str]]:
    """Load a pre-collected marker dump; malformed files fail closed."""
    try:
        dump = json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise EvidenceError(f"marker dump unreadable: {err}") from err
    ok = isinstance(dump, dict) and all(
        isinstance(k, str)
        and isinstance(v, list)
        and all(isinstance(m, str) for m in v)
        for k, v in dump.items()
    )
    if not ok:
        raise EvidenceError("marker dump is not a {nodeid: [str]} mapping")
    return dump


def collect_marker_dump(dump_path: Path) -> dict[str, list[str]]:
    """Collect the unfiltered marker dump for this working tree."""
    env = {
        **os.environ,
        "PYTHONPATH": str(_REPO_ROOT),
        "MARKER_DUMP": str(dump_path),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    cmd = [sys.executable, *_DUMP_ARGS]
    proc = subprocess.run(  # noqa: S603 - fixed pytest invocation
        cmd,
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if proc.returncode != 0 or not dump_path.is_file():
        tail = f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
        raise EvidenceError(f"unfiltered marker collection failed:\n{tail}")
    return load_marker_dump(dump_path)


def required_from_dump(
    dump: dict[str, list[str]],
    *,
    pit_marker: bool,
    path: str | None = None,
    paths: Sequence[str] = (),
) -> list[str]:
    """Derive required nodeids, validating every selector independently."""
    parts: list[list[str]] = []
    if pit_marker:
        if not (pit := [n for n, ms in dump.items() if "pit" in ms]):
            raise EvidenceError("pit selector matched no collected test")
        parts.append(pit)
    for sel in ([path] if path is not None else []) + list(paths):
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
        root = ET.parse(jp).getroot()  # noqa: S314 - internal CI junit artifact
        suites = list(root.iter("testsuite"))
        ks = ("tests", "errors", "failures", "skipped")
        tot, errs, fails, hskip = (sum(int(s.get(k, 0)) for s in suites) for k in ks)
        if errs or fails or tot != exp:
            msg = f"lane {lane} junit invalid ({tot}/{exp}, e={errs}, f={fails})"
            raise EvidenceError(msg)
        askip = 0
        for c in root.iter("testcase"):
            tags = ("error", "failure", "skipped")
            st = next((t for t in tags if c.find(t) is not None), "passed")
            askip += st == "skipped"
            k = (c.get("classname", ""), c.get("name", ""))
            outcomes.setdefault(k, []).append(st)
        if hskip != askip:
            raise EvidenceError(
                f"lane {lane} skipped header ({hskip}) != cases ({askip})"
            )
    return outcomes


def _check_buckets(buckets: dict[str, list[str]]) -> None:
    if any(buckets.values()):
        msg = "\n".join(
            f"{k} ({len(v)}):\n" + "\n".join(f"  {n}" for n in v[:20])
            for k, v in buckets.items()
            if v
        )
        raise EvidenceError(msg)


def run_checks(
    required: list[str], *, nodes_glob: str, junit_glob: str
) -> dict[str, object]:
    """Prove every required nodeid ran and passed exactly once."""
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
    _check_buckets(
        {
            "missing from junit evidence": [
                n for n in required if not out.get(_jkey(n))
            ],
            "required test(s) skipped in junit": [
                n for n in required if "skipped" in (out.get(_jkey(n)) or ())
            ],
            "required test(s) failed/errored in junit": [
                n
                for n in required
                if (o := out.get(_jkey(n)))
                and "skipped" not in o
                and any(s != "passed" for s in o)
            ],
        }
    )
    return {
        "required": len(required),
        "selection": "exactly-once",
        "junit": "lanes-consistent",
    }


def main(argv: list[str] | None = None) -> int:
    """Collect markers live or from ``--markers``, then verify fail-closed."""
    p = argparse.ArgumentParser(description=__doc__)
    for f in ("--nodes-glob", "--junit-glob"):
        p.add_argument(f)
    for f in ("--dump-to", "--markers"):
        p.add_argument(f, type=Path)
    p.add_argument("--pit-marker", action="store_true")
    p.add_argument("--path", action="append", default=[])
    a = p.parse_args(argv)
    if a.dump_to:
        if a.nodes_glob or a.junit_glob or a.markers:
            p.error("--dump-to runs alone")
        a.dump_to.parent.mkdir(parents=True, exist_ok=True)
        n = len(collect_marker_dump(a.dump_to))
        sys.stdout.write(json.dumps({"dumped": n}) + "\n")
        return 0
    if not (a.pit_marker or a.path):
        p.error("at least one selector (--pit-marker or --path) is required")
    if not (a.nodes_glob and a.junit_glob):
        p.error("--nodes-glob and --junit-glob are required for verification")
    if a.markers is not None:
        dump = load_marker_dump(a.markers)
    else:
        with tempfile.TemporaryDirectory() as td:
            dump = collect_marker_dump(Path(td) / "markers.json")
    req = required_from_dump(dump, pit_marker=a.pit_marker, paths=a.path)
    res = run_checks(req, nodes_glob=a.nodes_glob, junit_glob=a.junit_glob)
    res["suites"] = [*(["pit"] if a.pit_marker else []), *a.path]
    sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except EvidenceError as err:
        sys.stderr.write(f"required-suite evidence failed: {err}\n")
        raise SystemExit(1) from err
