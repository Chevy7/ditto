"""Run isolated pytest shards and require complete evidence before coverage merging."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path

from tooling.quality.slow_test_gate import parse_junit
from tooling.quality.test_selection import DEFAULT_SHARD_COUNT, SHARD_LANE_EXPR

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DURATION_MANIFEST = Path(__file__).with_name("shard_durations.json")
_DEF_SEC, _PAR_LANES, _INV_FIELDS = 0.4, 4, 2
_PYTEST_BASE_S = "-m pytest -o addopts= --import-mode=importlib -q"
_PYTEST_BASE = _PYTEST_BASE_S.split()
_PYTEST_RUN_S = (
    "--dist=loadfile --strict-markers --strict-config --durations=25"
    " --cov --cov-report="
)
_PYTEST_RUN = _PYTEST_RUN_S.split()


class ShardError(ValueError):
    """Shard evidence does not prove the complete current test inventory."""


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise ShardError(msg)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inventory(value: object) -> list[tuple[str, bool]]:
    if not isinstance(value, list):
        raise ShardError("inventory must be a list")
    out: list[tuple[str, bool]] = []
    for item in value:
        ok = (
            isinstance(item, list)
            and len(item) == _INV_FIELDS
            and isinstance(item[0], str)
            and isinstance(item[1], bool)
        )
        _need(ok, "malformed test inventory entry")
        out.append((item[0], item[1]))
    return out


def read_duration_manifest(path: Path) -> dict[str, float]:
    """Parse a duration manifest; missing file yields an empty mapping."""
    try:
        raw = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ShardError("duration manifest must be an object") from None
    out: dict[str, float] = {}
    for name, sec in raw.items():
        ok = (
            isinstance(name, str)
            and not isinstance(sec, bool)
            and isinstance(sec, int | float)
            and math.isfinite(sec)
            and sec >= 0.0
        )
        _need(ok, "duration manifest has a malformed entry")
        out[name] = float(sec)
    return out


@lru_cache(maxsize=1)
def _known_file_durations() -> dict[str, float]:
    return read_duration_manifest(_DURATION_MANIFEST)


def _wall(ser: float, par: Mapping[str, float]) -> float:
    return ser + max(max(par.values(), default=0.0), sum(par.values()) / _PAR_LANES)


def partition(
    inventory: Sequence[tuple[str, bool]],
    index: int,
    count: int,
    durations: Mapping[str, float] | None = None,
) -> list[tuple[str, bool]]:
    """Distribute every nodeid exactly once, balanced by file-affine LPT wall clock."""
    _need(0 <= index < count and bool(inventory), "invalid shard coords or empty")
    _need(len({n for n, _ in inventory}) == len(inventory), "duplicate test IDs")
    known = _known_file_durations() if durations is None else durations
    groups: dict[str, list[tuple[str, bool]]] = {}
    for rec in inventory:
        groups.setdefault(rec[0].split("::", 1)[0], []).append(rec)
    w = {
        k: float(known[k]) if k in known else _DEF_SEC * len(v)
        for k, v in groups.items()
    }
    budget = (sum(w.values()) / count) * 0.6 if w else 0.0
    units: list[tuple[float, str, list[tuple[str, bool]], str]] = []
    for name, recs in groups.items():
        per = w[name] / len(recs)
        if w[name] > budget and len(recs) > 1:
            t, ordered = min(count, len(recs)), sorted(recs)
            units.extend(
                (per, f"{ordered[0][0]}#{s}", ordered[s::t], name) for s in range(t)
            )
        else:
            units.append((per, recs[0][0], recs, name))
    ser_s, par_b, bkts = (
        [0.0] * count,
        [{} for _ in range(count)],
        [[] for _ in range(count)],
    )
    for per, _tie, recs, orig in sorted(units, key=lambda u: (-u[0] * len(u[2]), u[1])):
        us = per * sum(1 for _, s in recs if s)
        up = per * sum(1 for _, s in recs if not s)
        best = min(
            range(count),
            key=lambda s: (
                _wall(
                    ser_s[s] + us,
                    {**par_b[s], orig: par_b[s].get(orig, 0.0) + up}
                    if up
                    else par_b[s],
                ),
                s,
            ),
        )
        ser_s[best] += us
        if up:
            par_b[best][orig] = par_b[best].get(orig, 0.0) + up
        bkts[best].extend(recs)
    return sorted(bkts[index])


def verify_manifests(directory: Path, commit: str, count: int) -> list[Path]:
    """Reject missing, stale, changed or incomplete shard evidence."""
    manifests = sorted(directory.glob("shard-*.json"))
    _need(len(manifests) == count, "missing or extra shard manifests")
    inv: list[tuple[str, bool]] | None = None
    seen, cov_files = set(), []
    for path in manifests:
        rep = json.loads(path.read_text("utf-8"))
        idx = rep["index"]
        bad = (
            rep["commit"] != commit
            or rep["count"] != count
            or rep["status"] != "passed"
            or idx in seen
        )
        _need(not bad, "failed, duplicate or stale shard")
        cur = _inventory(rep["inventory"])
        _need(inv is None or cur == inv, "shards collected different test inventories")
        inv = cur
        _need(
            _inventory(rep["selected"]) == partition(cur, idx, count),
            "selection mismatch",
        )
        seen.add(idx)
        if not rep["selected"]:
            continue
        data = directory / f".coverage.shard-{idx}"
        ok = data.is_file() and _sha256(data) == rep["coverage_sha256"]
        _need(ok, "missing or changed shard coverage")
        cov_files.append(data)
    _need(seen == set(range(count)), "shard index set is incomplete")
    return cov_files


def _run(*args: str) -> None:
    subprocess.run([sys.executable, *args], check=True)  # noqa: S603 - fixed Python


def _wjson(path: Path, payload: object, *, indent: int | None = None) -> None:
    text = json.dumps(payload, indent=indent, separators=(",", ":"), allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def _begin_cov(
    out: Path, cov: str, rep_n: str, rep: dict[str, object]
) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    data = out.resolve() / cov
    data.unlink(missing_ok=True)
    os.environ["COVERAGE_FILE"] = str(data)
    rp = out / rep_n
    _wjson(rp, rep)
    return data, rp


def _finish_cov(rp: Path, rep: dict[str, object], data: Path, msg: str) -> None:
    _need(data.is_file(), msg)
    rep.update(status="passed", coverage_sha256=_sha256(data))
    _wjson(rp, rep)


def run_shard(output: Path, commit: str, index: int, count: int) -> None:
    """Run parallel then serial test lanes within one isolated runner."""
    with tempfile.TemporaryDirectory(prefix=f"shard-scratch-{index}-") as td:
        scratch = Path(td)
        inv_p = scratch / f"inventory-{index}.json"
        _run(
            *_PYTEST_BASE,
            "-p",
            "tooling.quality.pytest_inventory",
            "--inventory-output",
            str(inv_p),
            "--collect-only",
            "-m",
            SHARD_LANE_EXPR,
        )
        inv = _inventory(json.loads(inv_p.read_text("utf-8")))
        sel = partition(inv, index, count)
        rep: dict[str, object] = {
            "commit": commit,
            "index": index,
            "count": count,
            "inventory": inv,
            "selected": sel,
            "status": "failed",
        }
        data, rp = _begin_cov(
            output, f".coverage.shard-{index}", f"shard-{index}.json", rep
        )
        ran = False
        for serial in (False, True):
            nids = [n for n, s in sel if s is serial]
            if not nids:
                for p in (f"nodes-{index}-{serial}.txt", f"junit-{index}-{serial}.xml"):
                    (output / p).unlink(missing_ok=True)
                continue
            sp = output / f"nodes-{index}-{serial}.txt"
            sp.write_text("\n".join(nids) + "\n", encoding="utf-8")
            fp = scratch / f"files-{index}-{serial}.txt"
            files = sorted({n.split("::", 1)[0] for n in nids})
            fp.write_text("\n".join(files) + "\n", encoding="utf-8")
            j_arg = f"--junitxml={output / f'junit-{index}-{serial}.xml'}"
            tail = ["--cov-append"] if ran else []
            _run(
                *_PYTEST_BASE,
                "-n",
                "0" if serial else "4",
                *_PYTEST_RUN,
                j_arg,
                "-p",
                "tooling.quality.pytest_inventory",
                "--selection-input",
                str(sp),
                f"@{fp}",
                *tail,
            )
            ran = True
        if not sel:
            rep["status"] = "passed"
            _wjson(rp, rep)
            return
        _need(ran, "shard produced no coverage")
        _finish_cov(rp, rep, data, "shard produced no coverage")


def _verify_capacity(directory: Path, commit: str) -> list[Path]:
    rp = directory / "capacity.json"
    _need(rp.is_file(), "missing capacity slow-lane evidence")
    rep = json.loads(rp.read_text("utf-8"))
    data = directory / ".coverage.capacity"
    ok = (
        rep["commit"] == commit
        and rep["status"] == "passed"
        and data.is_file()
        and _sha256(data) == rep["coverage_sha256"]
    )
    _need(ok, "capacity slow-lane evidence is stale or changed")
    return [data]


def run_capacity(output: Path, commit: str) -> None:
    """Run the capacity slow lane serially with coverage evidence."""
    rep: dict[str, object] = {"commit": commit, "status": "failed"}
    data, rp = _begin_cov(output, ".coverage.capacity", "capacity.json", rep)
    j_arg = f"--junitxml={output / 'junit-capacity.xml'}"
    _run(*_PYTEST_BASE, "-n", "0", *_PYTEST_RUN[1:], "-m", "capacity", j_arg)
    _finish_cov(rp, rep, data, "capacity lane produced no coverage")


def _glob_paths(pattern: str) -> list[Path]:
    base, rest = [], []
    for part in Path(pattern).parts:
        (rest if rest or any(c in part for c in "*?[") else base).append(part)
    root = Path(*base) if base else Path.cwd()
    return sorted(root.glob(str(Path(*rest)))) if rest else [Path(pattern)]


def _live(base: Path, module: str) -> bool:
    rel = Path(module)
    return (
        not rel.is_absolute()
        and ".." not in rel.parts
        and (t := base / rel).is_file()
        and t.resolve().is_relative_to(base.resolve())
    )


def prune_durations(
    manifest: Path, *, root: Path | None = None
) -> tuple[dict[str, float], list[str]]:
    """Remove manifest entries whose test files no longer exist under ``root``."""
    _need(manifest.is_file(), f"duration manifest does not exist: {manifest}")
    base, ex = root or _REPO_ROOT, read_duration_manifest(manifest)
    kept = {m: round(s, 3) for m, s in sorted(ex.items()) if _live(base, m)}
    _need(not ex or bool(kept), f"prune would remove every entry ({base})")
    _wjson(manifest, kept, indent=0)
    return kept, [m for m in sorted(ex) if m not in kept]


def refresh_durations(
    junit_globs: Sequence[str],
    manifest: Path,
    *,
    root: Path | None = None,
    prune: bool = True,
) -> dict[str, float]:
    """Merge per-file totals from junit evidence into the duration manifest."""
    base, merged, paths = root or _REPO_ROOT, read_duration_manifest(manifest), []
    for pat in junit_globs:
        matched = _glob_paths(pat)
        _need(bool(matched), f"no junit evidence matches {pat}")
        paths.extend(matched)
    parsed = parse_junit(paths, base)
    _need(bool(parsed), "junit matched but no testcase resolved under root")
    for mod, cases in parsed.items():
        merged[mod] = sum(cases.values())
    if prune:
        merged = {m: s for m, s in merged.items() if _live(base, m)}
    payload = {m: round(s, 3) for m, s in sorted(merged.items())}
    _wjson(manifest, payload, indent=0)
    return payload


def main() -> int:
    """Run a shard, capacity slow lane, or combine authenticated coverage."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("run", "combine", "capacity"))
    p.add_argument("--output", type=Path, default=Path("build/test-shards"))
    p.add_argument("--commit", required=True)
    p.add_argument("--count", type=int, default=DEFAULT_SHARD_COUNT)
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--skip-capacity", action="store_true")
    a = p.parse_args()
    os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
    os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"
    if a.mode == "run":
        run_shard(a.output, a.commit, a.index, a.count)
    elif a.mode == "capacity":
        run_capacity(a.output, a.commit)
    else:
        cap = [] if a.skip_capacity else _verify_capacity(a.output, a.commit)
        data = verify_manifests(a.output, a.commit, a.count) + cap
        _run("-m", "coverage", "combine", "--keep", *map(str, data))
        _run("-m", "coverage", "json", "-o", "coverage.json")
        _run("-m", "coverage", "xml", "-o", "coverage.xml")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
