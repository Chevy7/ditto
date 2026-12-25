"""Run isolated pytest shards and require complete evidence before coverage merging."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import Path

import coverage

from tooling.ci.attempt_artifacts import (
    collect_attempt_directories,
    ensure_disjoint_directories,
    resolve_run_attempt,
)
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
    known = (
        read_duration_manifest(_DURATION_MANIFEST) if durations is None else durations
    )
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
    ser_s = [0.0] * count
    par_b: list[dict[str, float]] = [{} for _ in range(count)]
    bkts: list[list[tuple[str, bool]]] = [[] for _ in range(count)]
    for per, _tie, recs, orig in sorted(units, key=lambda u: (-u[0] * len(u[2]), u[1])):
        us = per * sum(1 for _, s in recs if s)
        up = per * sum(1 for _, s in recs if not s)

        def _cost(
            s: int, _us: float = us, _up: float = up, _o: str = orig
        ) -> tuple[float, int]:
            p = {**par_b[s], _o: par_b[s].get(_o, 0.0) + _up} if _up else par_b[s]
            return _wall(ser_s[s] + _us, p), s

        best = min(range(count), key=_cost)
        ser_s[best] += us
        if up:
            par_b[best][orig] = par_b[best].get(orig, 0.0) + up
        bkts[best].extend(recs)
    return sorted(bkts[index])


def _resolve_shard_attempt(explicit: int | None) -> int:
    try:
        return resolve_run_attempt(explicit)
    except ValueError as err:
        raise ShardError(str(err)) from err


def _allowed_shard_filenames(idx: int) -> frozenset[str]:
    return frozenset(
        {
            f"shard-{idx}.json",
            f".coverage.shard-{idx}",
            f"nodes-{idx}-False.txt",
            f"nodes-{idx}-True.txt",
            f"junit-{idx}-False.xml",
            f"junit-{idx}-True.xml",
        }
    )


def _verify_shard_lane_evidence(
    directory: Path, idx: int, selected: Sequence[tuple[str, bool]]
) -> None:
    for serial in (False, True):
        expected_nodes = [n for n, is_ser in selected if is_ser is serial]
        nodes_file = directory / f"nodes-{idx}-{serial}.txt"
        junit_file = directory / f"junit-{idx}-{serial}.xml"
        if not expected_nodes:
            _need(
                not nodes_file.exists() and not junit_file.exists(),
                f"unexpected lane evidence for empty shard {idx} (serial={serial})",
            )
            continue
        _need(
            not nodes_file.is_symlink() and nodes_file.is_file(),
            f"missing shard nodes evidence: {nodes_file.name}",
        )
        _need(
            not junit_file.is_symlink()
            and junit_file.is_file()
            and junit_file.stat().st_size > 0,
            f"missing or empty shard junit evidence: {junit_file.name}",
        )
        actual_nodes = [
            ln for ln in nodes_file.read_text("utf-8").splitlines() if ln.strip()
        ]
        _need(
            actual_nodes == expected_nodes,
            f"shard nodes mismatch in {nodes_file.name}",
        )


def select_highest_attempt_shards(
    attempts_dir: Path,
    output_dir: Path,
    *,
    commit: str,
    count: int,
    max_attempt: int | None = None,
) -> dict[int, int]:
    """Stage strictly the highest ``run_attempt`` directory per shard."""
    _need(count >= 1, f"invalid shard count: {count}")
    _, res_out = ensure_disjoint_directories((attempts_dir, output_dir), ShardError)
    chosen_dirs = collect_attempt_directories(
        attempts_dir,
        prefix="backend-shard",
        expected_ids=[str(idx) for idx in range(count)],
        max_attempt=max_attempt,
        error_cls=ShardError,
    )
    selected_dirs: list[tuple[int, int, Path]] = []
    for item in chosen_dirs:
        idx = int(item.item_id)
        best_attempt = item.attempt
        best_dir = item.directory
        allowed = _allowed_shard_filenames(idx)
        for child in sorted(best_dir.iterdir(), key=lambda p: p.name):
            _need(
                not child.is_symlink() and child.is_file() and child.name in allowed,
                f"unexpected or symlink entry in {best_dir.name}: {child.name}",
            )
        manifest_path = best_dir / f"shard-{idx}.json"
        _need(manifest_path.is_file(), f"missing shard-{idx}.json in {best_dir.name}")
        try:
            rep = json.loads(manifest_path.read_text("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
            raise ShardError(f"malformed shard-{idx}.json in {best_dir.name}") from err
        _need(
            isinstance(rep, dict) and rep.get("run_attempt") == best_attempt,
            f"shard-{idx}.json run_attempt mismatch in {best_dir.name}",
        )
        selected_dirs.append((idx, best_attempt, best_dir))

    shutil.rmtree(res_out, ignore_errors=True)
    res_out.mkdir(parents=True, exist_ok=True)
    chosen: dict[int, int] = {}
    for idx, best_attempt, best_dir in selected_dirs:
        for child in sorted(best_dir.iterdir(), key=lambda p: p.name):
            shutil.copy2(child, res_out / child.name)
        chosen[idx] = best_attempt
    verify_manifests(res_out, commit, count, require_lane_files=True)
    return chosen


def verify_manifests(
    directory: Path,
    commit: str,
    count: int,
    *,
    require_lane_files: bool = False,
) -> list[Path]:
    """Reject missing, stale, changed or incomplete shard evidence."""
    manifests = sorted(directory.glob("shard-*.json"))
    _need(len(manifests) == count, "missing or extra shard manifests")
    inv: list[tuple[str, bool]] | None = None
    seen, cov_files = set(), []
    for path in manifests:
        _need(not path.is_symlink() and path.is_file(), f"invalid manifest: {path}")
        rep = json.loads(path.read_text("utf-8"))
        idx = rep["index"]
        ra = rep.get("run_attempt", 1)
        bad_ra = not isinstance(ra, int) or isinstance(ra, bool) or ra < 1
        bad = (
            bad_ra
            or rep["commit"] != commit
            or rep["count"] != count
            or rep["status"] != "passed"
            or idx in seen
        )
        _need(not bad, "failed, duplicate or stale shard")
        cur = _inventory(rep["inventory"])
        _need(inv is None or cur == inv, "shards collected different test inventories")
        inv = cur
        sel = _inventory(rep["selected"])
        _need(sel == partition(cur, idx, count), "selection mismatch")
        if require_lane_files:
            _verify_shard_lane_evidence(directory, idx, sel)
        seen.add(idx)
        if not sel:
            continue
        data = directory / f".coverage.shard-{idx}"
        ok = (
            not data.is_symlink()
            and data.is_file()
            and _sha256(data) == rep["coverage_sha256"]
        )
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
    res_out = out.resolve()
    data = res_out / cov
    data.unlink(missing_ok=True)
    for stale in res_out.glob(f"{cov}.*"):
        if not stale.is_symlink() and stale.is_file():
            stale.unlink(missing_ok=True)
    os.environ["COVERAGE_FILE"] = str(data)
    rp = out / rep_n
    _wjson(rp, rep)
    return data, rp


_SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")
_COV_PID_RE = re.compile(r"\.pid(\d+)\.")
_FINALIZED_COV_RE = re.compile(r"\.H[A-Za-z0-9]{10}h$")


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _has_inflight_coverage_writer(data: Path) -> bool:
    for entry in data.parent.glob(f"{data.name}.*"):
        base_name = entry.name
        for suffix in _SIDECAR_SUFFIXES:
            if base_name.endswith(suffix):
                base_name = base_name.removesuffix(suffix)
                break
        if _FINALIZED_COV_RE.search(base_name):
            continue
        m = _COV_PID_RE.search(base_name)
        if m is not None and _pid_is_alive(int(m.group(1))):
            return True
    return False


def _wait_for_live_coverage_writers(data: Path, timeout_sec: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline and _has_inflight_coverage_writer(data):
        time.sleep(0.05)


def _combine_residual_coverage(data: Path) -> None:
    """Await exiting subprocess writers and fold ``.coverage.shard-<i>.*``."""
    for _ in range(2):
        _wait_for_live_coverage_writers(data)
        extra = [
            p
            for p in sorted(data.parent.glob(f"{data.name}.*"))
            if not p.is_symlink()
            and p.is_file()
            and not p.name.endswith(_SIDECAR_SUFFIXES)
        ]
        if not extra:
            break
        cov = coverage.Coverage(data_file=str(data), data_suffix=False)
        cov.load()
        cov.combine(strict=False, keep=False)
        cov.save()
    for sidecar in data.parent.glob(f"{data.name}.*"):
        if (
            not sidecar.is_symlink()
            and sidecar.is_file()
            and sidecar.name.endswith(_SIDECAR_SUFFIXES)
        ):
            sidecar.unlink(missing_ok=True)


def run_shard(
    output: Path,
    commit: str,
    index: int,
    count: int,
    *,
    run_attempt: int | None = None,
) -> None:
    """Run parallel then serial test lanes within one isolated runner."""
    eff_attempt = _resolve_shard_attempt(run_attempt)
    with tempfile.TemporaryDirectory(prefix=f"shard-scratch-{index}-") as td:
        scratch, inv_p = Path(td), Path(td) / f"inventory-{index}.json"
        p_mod = "tooling.quality.pytest_inventory"
        c_args = ("-p", p_mod, "--inventory-output", str(inv_p), "--collect-only")
        _run(*_PYTEST_BASE, *c_args, "-m", SHARD_LANE_EXPR)
        inv = _inventory(json.loads(inv_p.read_text("utf-8")))
        sel = partition(inv, index, count)
        rep: dict[str, object] = {
            "commit": commit,
            "run_attempt": eff_attempt,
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
            sp, fp = (
                output / f"nodes-{index}-{serial}.txt",
                scratch / f"files-{index}-{serial}.txt",
            )
            sp.write_text("\n".join(nids) + "\n", encoding="utf-8")
            files = sorted({n.split("::", 1)[0] for n in nids})
            fp.write_text("\n".join(files) + "\n", encoding="utf-8")
            j_arg = f"--junitxml={output / f'junit-{index}-{serial}.xml'}"
            tail = ["--cov-append"] if ran else []
            s_args = ("-p", p_mod, "--selection-input", str(sp), f"@{fp}")
            nw = (
                "0"
                if serial
                else str(max(1, min(_PAR_LANES, os.cpu_count() or _PAR_LANES)))
            )
            _run(*_PYTEST_BASE, "-n", nw, *_PYTEST_RUN, j_arg, *s_args, *tail)
            ran = True
        if not sel:
            rep["status"] = "passed"
            _wjson(rp, rep)
            return
        _need(ran and data.is_file(), "shard produced no coverage")
        _combine_residual_coverage(data)
        allowed = _allowed_shard_filenames(index)
        stray = sorted(p.name for p in output.iterdir() if p.name not in allowed)
        _need(not stray, f"unexpected files after shard {index} run: {stray}")
        rep.update(status="passed", coverage_sha256=_sha256(data))
        _wjson(rp, rep)


def _glob_paths(pattern: str) -> list[Path]:
    base, rest = [], []
    for part in Path(pattern).parts:
        (rest if rest or any(c in part for c in "*?[") else base).append(part)
    root = Path(*base) if base else Path.cwd()
    return sorted(root.glob(str(Path(*rest)))) if rest else [Path(pattern)]


def _live(base: Path, module: str) -> bool:
    rel = Path(module)
    ok_r = not rel.is_absolute() and ".." not in rel.parts
    return (
        ok_r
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


def main(argv: Sequence[str] | None = None) -> int:
    """Run a shard or combine authenticated shard coverage."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("run", "combine"))
    p.add_argument("--output", type=Path, default=Path("build/test-shards"))
    p.add_argument("--attempts-dir", type=Path, default=None)
    p.add_argument("--commit", required=True)
    p.add_argument("--count", type=int, default=DEFAULT_SHARD_COUNT)
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--run-attempt", type=int, default=None)
    p.add_argument("--max-attempt", type=int, default=None)
    a = p.parse_args(argv)
    os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
    os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"
    if a.mode == "run":
        run_shard(a.output, a.commit, a.index, a.count, run_attempt=a.run_attempt)
    else:
        if a.attempts_dir is not None:
            select_highest_attempt_shards(
                a.attempts_dir,
                a.output,
                commit=a.commit,
                count=a.count,
                max_attempt=a.max_attempt,
            )
        data = verify_manifests(
            a.output,
            a.commit,
            a.count,
            require_lane_files=a.attempts_dir is not None,
        )
        _run("-m", "coverage", "combine", "--keep", *map(str, data))
        _run("-m", "coverage", "json", "-o", "coverage.json")
        _run("-m", "coverage", "xml", "-o", "coverage.xml")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
