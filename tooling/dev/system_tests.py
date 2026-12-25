#!/usr/bin/env python3
"""Run Playwright against a production Web build and an isolated real API."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from types import FrameType
from typing import NamedTuple
from zoneinfo import ZoneInfo

from ditto_data.reference.store import ReferenceStore
from ditto_platform.foundation.util.io import atomic_bytes_write

from tooling.ci.system_e2e_groups import (
    GROUPS_BY_NAME as _GROUPS_BY_NAME,
)
from tooling.ci.system_e2e_groups import (
    SCHEMA as _GROUP_MANIFEST_SCHEMA,
)
from tooling.ci.system_e2e_groups import (
    SYSTEM_E2E_GROUPS,
)
from tooling.ci.system_e2e_groups import (
    validate_system_e2e_groups as _validate_groups,
)
from tooling.dev import supervisor as sup
from tooling.dev.toolchain import node_executable, validate_toolchain
from tooling.quality.concurrency_budget import (
    THREAD_CAP_KEYS,
    compute_concurrency_budget,
)

_WEB_FINGERPRINT_SCHEMA = "ditto.web-build-fingerprint.v2"
_MUTABLE_DIST_REL_FILES = frozenset({"ditto-runtime-config.json"})
_MAX_PORT_ALLOC, _MAX_ATTEMPTS, _FIX_TIMEOUT, _TAIL = 64, 3, 60, 60
_PRI_S = "cohort,workstation-v2,outage,timeout,compatibility,restart"
PRIMARY_SPECS = tuple(f"{n}.spec.ts" for n in _PRI_S.split(","))
SUPPORTED_PROJECTS = ("chromium", "webkit")
_VITE_PREV_S = "preview --host 127.0.0.1 --strictPort --port"
_VITE_PREV = _VITE_PREV_S.split()
_BLACKHOLE_CODE = (
    "import socket,sys,threading as t\n"
    "s=socket.create_server(('127.0.0.1',int(sys.argv[1])))\n"
    "def h(c):\n c.recv(65536);t.Event().wait()\n"
    "while True:\n c,_=s.accept();t.Thread(target=h,args=(c,),daemon=True).start()"
)


class _FixtureLane(NamedTuple):
    target: str
    prefix: str
    spec: str

    @property
    def name(self) -> str:
        return self.spec.removesuffix(".spec.ts")


class _LaneOutcome(NamedTuple):
    name: str
    seconds: float
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _RunCtx:
    root: Path
    web_root: Path
    node: str
    env: dict[str, str]
    cancel: threading.Event
    capture: bool
    project: str


_F_MOD = "tests.system.fixtures."
_LANE_SPECS = (
    ("today_markets_v2_app:app", "ditto-sys-tm2-", "today-markets-v2.spec.ts"),
    ("phase3_closed_loop_app:app", "ditto-sys-p3-", "phase3-closed-loop.spec.ts"),
    ("watchlist_chart_app:app", "ditto-sys-wl-", "watchlist-instrument-chart.spec.ts"),
    ("backtest_nav_app:app", "ditto-sys-bt-", "backtest-research-loop.spec.ts"),
    ("factor_series_app:app", "ditto-sys-fac-", "factor-charts.spec.ts"),
    ("n3_v15_workbench_app:app", "ditto-sys-n3-", "n3-v15-decision-workbench.spec.ts"),
    ("n3_v15_workbench_app:app", "ditto-sys-v15-", "v15-visual-craft.spec.ts"),
    ("n4_sota_workbench_app:app", "ditto-sys-n4-", "n4-sota-quant-workbench.spec.ts"),
)
FIXTURE_LANES = tuple(_FixtureLane(f"{_F_MOD}{t}", p, s) for t, p, s in _LANE_SPECS)
_LANES_BY_NAME = {ln.name: ln for ln in FIXTURE_LANES}
_LOCK, _RESERVED, _PROCS = threading.Lock(), set(), []


class _PortCollision(RuntimeError):
    pass


def _acquire_ports() -> tuple[int, int]:
    with _LOCK:
        for _ in range(_MAX_PORT_ALLOC):
            a, w = sup.service_ports(0, 0)
            if a not in _RESERVED and w not in _RESERVED:
                _RESERVED.update((a, w))
                return a, w
    raise RuntimeError("could not allocate distinct loopback ports")


@contextmanager
def _reserved_ports(
    existing: tuple[int, int] | None = None,
) -> Generator[tuple[int, int]]:
    ap, wp = existing if existing is not None else _acquire_ports()
    try:
        yield ap, wp
    finally:
        with _LOCK:
            _RESERVED.discard(ap)
            _RESERVED.discard(wp)


def _terminate_all() -> None:
    with _LOCK:
        procs, _ = list(_PROCS), _PROCS.clear()
    for p in procs:
        if p.poll() is None:
            try:
                sup.terminate_managed(p)
            except (OSError, RuntimeError):
                pass


def validate_system_e2e_groups() -> None:
    """Verify SYSTEM_E2E_GROUPS partitions all 9 lanes once with safe isolation."""
    _validate_groups({"primary", *(_LANES_BY_NAME)}, SYSTEM_E2E_GROUPS)


def resolve_group(name: str) -> tuple[bool, list[_FixtureLane], int]:
    """Resolve a named CI E2E group into (run_primary, fixture_lanes, workers)."""
    validate_system_e2e_groups()
    key = name.strip()
    if (group := _GROUPS_BY_NAME.get(key)) is None:
        valid = ", ".join(g.name for g in SYSTEM_E2E_GROUPS)
        raise ValueError(f"unknown system group '{name}' (valid: {valid})")
    run_primary, lanes = resolve_lanes(group.lanes)
    return run_primary, lanes, group.workers


def resolve_lanes(requested: Sequence[str]) -> tuple[bool, list[_FixtureLane]]:
    """Resolve requested system-test lane names into (run_primary, fixture_lanes)."""
    if not requested:
        return True, list(FIXTURE_LANES)
    run_primary, selected, seen = False, [], set()
    for raw in requested:
        name = raw.strip().removesuffix(".spec.ts")
        if name == "primary":
            run_primary = True
        elif (lane := _LANES_BY_NAME.get(name)) is None:
            raise ValueError(f"unknown system lane '{raw}'")
        elif name not in seen:
            seen.add(name)
            selected.append(lane)
    return run_primary, selected


_resolve_lanes = resolve_lanes


def _run(
    cmd: list[str], root: Path, env: dict[str, str], *, capture: bool = False
) -> None:
    detail = ""
    if capture:
        proc = sup.spawn_managed(cmd, root, env, capture_output=True)
        with _LOCK:
            _PROCS.append(proc)
        try:
            out, _ = proc.communicate()
        except BaseException:
            sup.terminate_managed(proc)
            raise
        code = proc.returncode
        detail = "\n".join(out.decode(errors="replace").splitlines()[-_TAIL:])
    else:
        code = subprocess.run(cmd, cwd=root, env=env, check=False).returncode
    if code != 0:
        msg = f"command failed ({code}): {' '.join(cmd)}"
        raise RuntimeError(f"{msg}\n{detail}" if detail else msg)


def _set_dirs(env: dict[str, str], tmp: Path, ap: int, wp: int, *, cfg: bool) -> None:
    keys = [("STATE_ROOT", "state"), ("CACHE_ROOT", "cache"), ("LOG_DIR", "logs")]
    if cfg:
        keys.append(("CONFIG_ROOT", "config"))
    for k, leaf in keys:
        (d := tmp / leaf).mkdir(parents=True, exist_ok=True)
        env[f"DITTO_{k}"] = str(d)
    wo = f"http://127.0.0.1:{wp}"
    env.update(
        CORS_ORIGINS=wo,
        DITTO_CORS_ORIGINS=wo,
        DITTO_SYSTEM_WEB_ORIGIN=wo,
        DITTO_SYSTEM_API_ORIGIN=f"http://127.0.0.1:{ap}",
    )


def _blackhole_command(port: int) -> list[str]:
    return [sys.executable, "-c", _BLACKHOLE_CODE, str(port)]


def _run_pw(ctx: _RunCtx, spec: str, env: dict[str, str]) -> None:
    if ctx.cancel.is_set():
        raise RuntimeError("lane cancelled")
    out = str(Path(env["DITTO_SYSTEM_OUTPUT_ROOT"]) / Path(spec).stem)
    cli = str(ctx.root / "node_modules/@playwright/test/cli.js")
    cfg = str(ctx.root / "tests/system/playwright.config.ts")
    cmd = [ctx.node, cli, "test", "--config", cfg, f"--project={ctx.project}", spec]
    _run(cmd, ctx.root, {**env, "DITTO_SYSTEM_OUTPUT_ROOT": out}, capture=ctx.capture)


def _spawn_ready(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    *,
    port: int,
    path: str,
    timeout: float,
) -> subprocess.Popen[bytes]:
    proc = sup.spawn_managed(cmd, cwd, env)
    with _LOCK:
        _PROCS.append(proc)
    try:
        sup.wait_until_ready("127.0.0.1", port, path, proc, timeout)
    except BaseException as err:
        sup.terminate_managed(proc)
        if isinstance(err, (RuntimeError, TimeoutError)):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    s.bind(("127.0.0.1", port))
                except OSError:
                    raise _PortCollision(f"port {port} in use: {err}") from err
        raise
    return proc


@contextmanager
def _web_preview(
    ctx: _RunCtx, serve: Path, ap: int, wp: int, env: dict[str, str], *, copy: bool
) -> Generator[None]:
    if copy:
        shutil.copytree(ctx.web_root / "dist", serve / "dist")
    cfg = {"schemaVersion": 1, "runtime": "live", "apiOrigin": f"http://127.0.0.1:{ap}"}
    raw = (json.dumps(cfg, separators=(",", ":")) + "\n").encode()
    atomic_bytes_write(raw, serve / "dist/ditto-runtime-config.json")
    vite = str(ctx.root / "apps/web/node_modules/vite/bin/vite.js")
    cmd = [ctx.node, vite, *_VITE_PREV, str(wp)]
    web = _spawn_ready(cmd, serve, env, port=wp, path="/", timeout=30)
    try:
        yield
    finally:
        sup.terminate_managed(web)


_WEEKDAY_LIMIT = 5


def _seed_primary_trading_calendar(state_root: Path) -> None:
    """Seed recent SSE open weekdays so real-calendar QueryClock stepping works."""
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    start = today - timedelta(days=45)
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= today:
        days.append((cur, cur.weekday() < _WEEKDAY_LIMIT))
        cur += timedelta(days=1)
    ReferenceStore(state_root).upsert_trading_calendar("SSE", days)


def _run_primary_cohort(
    ctx: _RunCtx, serve: Path, ports: tuple[int, int], *, copy: bool
) -> None:
    ap, wp = ports
    api: subprocess.Popen[bytes] | None = None
    if state_root := ctx.env.get("DITTO_STATE_ROOT"):
        _seed_primary_trading_calendar(Path(state_root))

    def start(cmd: list[str], *, listen_only: bool = False) -> subprocess.Popen[bytes]:
        if listen_only:
            p = sup.spawn_managed(cmd, ctx.root, ctx.env)
            with _LOCK:
                _PROCS.append(p)
            try:
                sup.wait_until_listening("127.0.0.1", ap, p, timeout=5)
            except BaseException:
                sup.terminate_managed(p)
                raise
            return p
        return _spawn_ready(cmd, ctx.root, ctx.env, port=ap, path="/readyz", timeout=60)

    try:
        api = start(sup.backend_command(ap))
        with _web_preview(ctx, serve, ap, wp, ctx.env, copy=copy):
            _run_pw(ctx, "cohort.spec.ts", ctx.env)
            _run_pw(ctx, "workstation-v2.spec.ts", ctx.env)
            sup.terminate_managed(api)
            api = None
            _run_pw(ctx, "outage.spec.ts", ctx.env)
            api = start(_blackhole_command(ap), listen_only=True)
            _run_pw(ctx, "timeout.spec.ts", ctx.env)
            sup.terminate_managed(api)
            api = start(sup.backend_command(ap, f"{_F_MOD}incompatible_cohort_app:app"))
            _run_pw(ctx, "compatibility.spec.ts", ctx.env)
            sup.terminate_managed(api)
            api = start(sup.backend_command(ap))
            _run_pw(ctx, "restart.spec.ts", ctx.env)
    finally:
        if api is not None:
            sup.terminate_managed(api)


def _run_primary(
    ctx: _RunCtx, ports: tuple[int, int], *, isolate: bool
) -> _LaneOutcome:
    t0 = time.monotonic()
    with _reserved_ports(ports):
        try:
            if isolate:
                with tempfile.TemporaryDirectory(
                    prefix="ditto-sys-pri-", dir="/tmp"
                ) as td:
                    _run_primary_cohort(ctx, Path(td) / "web", ports, copy=True)
            else:
                _run_primary_cohort(ctx, ctx.web_root, ports, copy=False)
            return _LaneOutcome("primary", time.monotonic() - t0)
        except (OSError, RuntimeError, TimeoutError, ValueError) as err:
            return _LaneOutcome("primary", time.monotonic() - t0, str(err))


def _run_fixture(ctx: _RunCtx, lane: _FixtureLane) -> _LaneOutcome:
    if ctx.cancel.is_set():
        return _LaneOutcome(lane.name, 0.0, "interrupted before start")
    t0, detail = time.monotonic(), "lane did not run"
    for att in range(1, _MAX_ATTEMPTS + 1):
        with _reserved_ports() as (ap, wp):
            try:
                with tempfile.TemporaryDirectory(prefix=lane.prefix, dir="/tmp") as td:
                    fr, fenv = Path(td), dict(ctx.env)
                    _set_dirs(fenv, fr, ap, wp, cfg=False)
                    fenv.update(
                        DITTO_ACCEPTANCE_DATA_ROOT=str(fr), DITTO_ENVIRONMENT="testing"
                    )
                    cmd = sup.backend_command(ap, lane.target)
                    api = _spawn_ready(
                        cmd,
                        ctx.root,
                        fenv,
                        port=ap,
                        path="/healthz",
                        timeout=_FIX_TIMEOUT,
                    )
                    try:
                        with _web_preview(ctx, fr / "web", ap, wp, fenv, copy=True):
                            _run_pw(ctx, lane.spec, fenv)
                    finally:
                        sup.terminate_managed(api)
                return _LaneOutcome(lane.name, time.monotonic() - t0)
            except _PortCollision as err:
                detail = str(err)
                msg = f"system: {lane.name}: {err} ({att}/{_MAX_ATTEMPTS})"
                print(msg, file=sys.stderr, flush=True)
            except (OSError, RuntimeError, TimeoutError, ValueError) as err:
                return _LaneOutcome(lane.name, time.monotonic() - t0, str(err))
    return _LaneOutcome(lane.name, time.monotonic() - t0, detail)


def _lane_repro_command(lane_name: str, project: str) -> str:
    proj = f" --project {project}" if project != "chromium" else ""
    return f"task test-system -- --lane {lane_name} --workers 1{proj}"


def _extract_error_headline(error: str | None) -> str:
    lines = [ln.strip() for ln in (error or "").splitlines() if ln.strip()]
    if not lines:
        return "failed"
    if lines[0].startswith("command failed (") and len(lines) > 1:
        for ln in lines[1:]:
            if any(
                tok in ln
                for tok in ("Error:", "Expected", "Received", "Timed out", "FAILED")
            ):
                return ln
        return lines[-1]
    return lines[0]


def _escape_gha_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _emit_lane_failure(outcome: _LaneOutcome, project: str) -> None:
    repro = _lane_repro_command(outcome.name, project)
    msg = (
        f"system: {outcome.name} FAILED in {outcome.seconds:.1f}s\n"
        f"{outcome.error}\n"
        f"repro: {repro}"
    )
    print(msg, file=sys.stderr, flush=True)
    if os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true":
        headline = _escape_gha_data(_extract_error_headline(outcome.error)[:200])
        print(
            f"::error title=system-e2e ({outcome.name})::"
            f"lane {outcome.name} failed in {outcome.seconds:.1f}s "
            f"({headline}) | repro: {repro}",
            flush=True,
        )


def _execute_lanes(
    ctx: _RunCtx,
    primary_ports: tuple[int, int],
    run_primary: bool,
    lanes: Sequence[_FixtureLane],
    workers: int,
) -> list[_LaneOutcome]:
    total = int(run_primary) + len(lanes)
    if not total:
        return []
    eff = max(1, min(workers, total))
    conc, env = eff > 1, dict(ctx.env)
    if conc:
        cap = str(max(1, (os.cpu_count() or 1) // eff))
        for name in THREAD_CAP_KEYS:
            env.setdefault(name, cap)
    rctx = _RunCtx(ctx.root, ctx.web_root, ctx.node, env, ctx.cancel, conc, ctx.project)
    outcomes: list[_LaneOutcome] = []
    ex = ThreadPoolExecutor(max_workers=eff)
    try:
        futs = (
            [ex.submit(_run_primary, rctx, primary_ports, isolate=True)]
            if run_primary
            else []
        )
        if not run_primary:
            with _reserved_ports(primary_ports):
                pass
        futs.extend(ex.submit(_run_fixture, rctx, ln) for ln in lanes)
        for fut in as_completed(futs):
            o = fut.result()
            if o.error is None:
                print(f"system: {o.name} passed in {o.seconds:.1f}s", flush=True)
            else:
                _emit_lane_failure(o, ctx.project)
            outcomes.append(o)
    except BaseException:
        ctx.cancel.set()
        _terminate_all()
        raise
    finally:
        try:
            ex.shutdown(wait=True, cancel_futures=True)
        except KeyboardInterrupt:
            _terminate_all()
            ex.shutdown(wait=False, cancel_futures=True)
    return outcomes


def _prepare_env(root: Path, td: Path, bout: Path, ap: int, wp: int) -> dict[str, str]:
    env = sup.isolated_runtime_environment(root, os.environ)
    _set_dirs(env, td, ap, wp, cfg=True)
    cfg_r = Path(env["DITTO_CONFIG_ROOT"])
    sup.write_observability_config(cfg_r, "testing", level="WARNING")
    sup.write_isolated_data_source_configuration(cfg_r, "testing")
    cohort = sup.development_cohort_environment(root)
    lock_h = hashlib.sha256((root / "uv.lock").read_bytes()).hexdigest()
    env.update(
        cohort,
        DITTO_SYSTEM_OUTPUT_ROOT=str(bout),
        ENVIRONMENT="testing",
        DITTO_RESEARCH_CODE_VERSION=cohort["DITTO_GIT_SHA"],
        DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH=lock_h,
    )
    env.pop("VITE_API_BASE_URL", None)
    env.pop("VITE_USE_MOCK", None)
    return env


def _interrupt(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


_WEB_SKIP_DIRS = frozenset(
    {
        ".cache",
        ".tanstack",
        ".vite",
        ".vitest-manifests",
        ".vitest-reports",
        "coverage",
        "dist",
        "node_modules",
        "test-results",
    }
)
_WEB_FIXED_INPUTS = (
    "package.json",
    "pnpm-lock.yaml",
    "contracts/openapi/v1.json",
    "contracts/cohorts/compatibility-policy.json",
    "contracts/cohorts/compatibility-policy.sha256",
)
_WEB_FINGERPRINT_REL = Path(".cache/ditto-system/web-build-fingerprint.json")


def _non_empty_str(val: object) -> str | None:
    return val if isinstance(val, str) and bool(val.strip()) else None


def _policy_sha256(root: Path) -> str | None:
    policy_path = root / "contracts/cohorts/compatibility-policy.json"
    if not policy_path.is_file():
        return None
    try:
        return hashlib.sha256(policy_path.read_bytes()).hexdigest()
    except OSError:
        return None


def web_build_matches_cohort(
    root: Path, cohort: Mapping[str, str] | None = None
) -> bool:
    """Return True iff apps/web/dist metadata matches current cohort and policy."""
    meta_path = root / "apps/web/dist/ditto-build-metadata.json"
    if not meta_path.is_file():
        return False
    try:
        meta = json.loads(meta_path.read_text("utf-8"))
        expected = (
            cohort if cohort is not None else sup.development_cohort_environment(root)
        )
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
        return False
    if not isinstance(meta, dict):
        return False
    checks = (
        ("gitSha", "DITTO_GIT_SHA"),
        ("productVersion", "DITTO_PRODUCT_VERSION"),
        ("apiContractVersion", "DITTO_API_CONTRACT_VERSION"),
        ("apiContractSha256", "DITTO_API_CONTRACT_SHA256"),
    )
    for mk, ek in checks:
        mv, ev = _non_empty_str(meta.get(mk)), _non_empty_str(expected.get(ek))
        if mv is None or ev is None or mv != ev:
            return False
    expected_policy = _policy_sha256(root)
    policy_obj = meta.get("compatibilityPolicy")
    if expected_policy is None or not isinstance(policy_obj, dict):
        return False
    actual_policy = _non_empty_str(policy_obj.get("policySha256"))
    return actual_policy == expected_policy


def web_build_inputs_digest(root: Path) -> str:
    """Compute a deterministic SHA-256 digest of all Web production build inputs."""
    hasher = hashlib.sha256()

    def _feed_file(rel: str, path: Path) -> None:
        hasher.update(rel.encode("utf-8") + b"\0")
        if path.is_symlink():
            hasher.update(b"L\0" + str(path.readlink()).encode("utf-8") + b"\0")
            return
        if not path.is_file():
            hasher.update(b"M\0")
            return
        hasher.update(b"F\0")
        hasher.update(path.read_bytes())
        hasher.update(b"\0")

    for rel in _WEB_FIXED_INPUTS:
        _feed_file(rel, root / rel)

    web_root = root / "apps/web"
    if web_root.is_dir():
        collected: list[tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(web_root):
            dirnames[:] = sorted(d for d in dirnames if d not in _WEB_SKIP_DIRS)
            base = Path(dirpath)
            for fname in sorted(filenames):
                full = base / fname
                rel = full.relative_to(root).as_posix()
                if rel == "apps/web/src/routeTree.gen.ts":
                    continue
                collected.append((rel, full))
        for rel, full in sorted(collected, key=lambda item: item[0]):
            _feed_file(rel, full)
    return hasher.hexdigest()


def _is_regular_non_symlink(path: Path) -> bool:
    if path.is_symlink():
        return False
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _collect_immutable_dist_entries(dist_dir: Path) -> list[tuple[str, Path]] | None:
    if dist_dir.is_symlink() or not dist_dir.is_dir():
        return None
    if not all(
        _is_regular_non_symlink(dist_dir / name)
        for name in ("ditto-build-metadata.json", "index.html")
    ):
        return None
    entries: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(dist_dir, followlinks=False):
        cur = Path(dirpath)
        dirnames.sort()
        if any((cur / dname).is_symlink() for dname in dirnames):
            return None
        for fname in sorted(filenames):
            full = cur / fname
            if not _is_regular_non_symlink(full):
                return None
            rel = full.relative_to(dist_dir).as_posix()
            if rel not in _MUTABLE_DIST_REL_FILES:
                entries.append((rel, full))
    entries.sort(key=lambda item: item[0])
    return entries


def _dist_tree_manifest_digest(root: Path) -> tuple[str, int] | None:
    """Hash every immutable file in apps/web/dist, rejecting symlinks."""
    entries = _collect_immutable_dist_entries(root / "apps/web/dist")
    if entries is None:
        return None
    hasher = hashlib.sha256()
    try:
        for rel, full in entries:
            st_mode = stat.S_IMODE(full.lstat().st_mode)
            data = full.read_bytes()
            rel_b = rel.encode("utf-8")
            header = f"{len(rel_b)}:".encode("ascii") + rel_b
            meta = f"|{st_mode:o}|{len(data)}:".encode("ascii")
            hasher.update(header + meta + data + b"\n")
    except OSError:
        return None
    return hasher.hexdigest(), len(entries)


def _record_web_build_fingerprint(root: Path, input_sha256: str) -> None:
    fp_path = root / _WEB_FINGERPRINT_REL
    manifest = _dist_tree_manifest_digest(root)
    if manifest is None:
        fp_path.unlink(missing_ok=True)
        return
    tree_sha, file_count = manifest
    payload = {
        "schema": _WEB_FINGERPRINT_SCHEMA,
        "input_sha256": input_sha256,
        "dist_tree_sha256": tree_sha,
        "dist_file_count": file_count,
    }
    atomic_bytes_write((json.dumps(payload, sort_keys=True) + "\n").encode(), fp_path)


def web_build_reusable(root: Path, cohort: Mapping[str, str] | None = None) -> bool:
    """Return True iff apps/web/dist matches cohort, policy, inputs, and dist tree."""
    if not web_build_matches_cohort(root, cohort):
        return False
    fp_path = root / _WEB_FINGERPRINT_REL
    manifest = _dist_tree_manifest_digest(root)
    if not fp_path.is_file() or manifest is None:
        return False
    try:
        fp = json.loads(fp_path.read_text("utf-8"))
        cur_input = web_build_inputs_digest(root)
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    if not isinstance(fp, dict):
        return False
    tree_sha, file_count = manifest
    return (
        fp.get("schema") == _WEB_FINGERPRINT_SCHEMA
        and fp.get("input_sha256") == cur_input
        and fp.get("dist_tree_sha256") == tree_sha
        and fp.get("dist_file_count") == file_count
    )


def _prepare_web_build(
    root: Path, web_root: Path, pnpm: str, env: dict[str, str]
) -> None:
    reuse_mode = os.environ.get("DITTO_REUSE_WEB_BUILD", "").strip().lower()
    if reuse_mode == "1":
        if not web_build_matches_cohort(root, env):
            raise ValueError("reused Web build does not match current cohort")
        return
    if reuse_mode == "auto" and web_build_reusable(root, env):
        print("system: reusing cohort- and input-verified apps/web/dist", flush=True)
        return
    pre_digest = web_build_inputs_digest(root)
    _run([pnpm, "run", "build"], web_root, env)
    post_digest = web_build_inputs_digest(root)
    if pre_digest == post_digest:
        _record_web_build_fingerprint(root, post_digest)
    else:
        (root / _WEB_FINGERPRINT_REL).unlink(missing_ok=True)


def _resolve_run_attempt(explicit: int | None) -> int:
    raw_env = os.environ.get("GITHUB_RUN_ATTEMPT", "").strip()
    if explicit is not None:
        attempt = explicit
    elif raw_env:
        if not raw_env.isdigit():
            raise ValueError(f"invalid GITHUB_RUN_ATTEMPT: {raw_env!r}")
        attempt = int(raw_env)
    else:
        attempt = 1
    if attempt < 1:
        raise ValueError("--run-attempt must be >= 1")
    return attempt


def _parse_system_cli(
    argv: Sequence[str] | None,
) -> tuple[argparse.Namespace, bool, list[_FixtureLane], int, int]:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lane", action="append", default=[])
    p.add_argument("--group", default=None)
    p.add_argument("--workers", type=int, default=None)
    p.add_argument("--commit", default=None)
    p.add_argument("--run-attempt", type=int, default=None)
    p.add_argument("--project", choices=SUPPORTED_PROJECTS, default="chromium")
    a = p.parse_args(argv)
    run_attempt = _resolve_run_attempt(a.run_attempt)
    if a.group is not None and a.lane:
        raise ValueError("--group and --lane are mutually exclusive")
    if a.group is not None:
        run_primary, lanes, default_workers = resolve_group(a.group)
        if default_workers == 1 and a.workers is not None and a.workers != 1:
            raise ValueError(
                f"group '{a.group}' requires workers=1 isolation "
                f"(got --workers {a.workers})"
            )
    else:
        run_primary, lanes = _resolve_lanes(a.lane)
        default_workers = compute_concurrency_budget(env=os.environ).system_workers
    workers = default_workers if a.workers is None else a.workers
    if workers < 1:
        raise ValueError("--workers must be >= 1")
    return a, run_primary, lanes, workers, run_attempt


def main(argv: Sequence[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _interrupt)
    root = Path(__file__).resolve().parents[2]
    web_root = root / "apps/web"
    if (pnpm := shutil.which("pnpm")) is None:
        print("System tests require pnpm.", file=sys.stderr)
        return 1
    try:
        a, run_primary, lanes, workers, run_attempt = _parse_system_cli(argv)
        validate_toolchain(root)
        node, (ap, wp) = node_executable(root), _acquire_ports()
        cache_root, bout = root / ".cache/ditto-system", root / "build/system-e2e"
        cache_root.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(bout, ignore_errors=True)
        bout.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(dir=cache_root) as td:
            try:
                env = _prepare_env(root, Path(td), bout, ap, wp)
                _prepare_web_build(root, web_root, pnpm, env)
            except BaseException:
                with _reserved_ports((ap, wp)):
                    pass
                raise
            ctx = _RunCtx(
                root, web_root, node, env, threading.Event(), False, a.project
            )
            outcomes = _execute_lanes(ctx, (ap, wp), run_primary, lanes, workers)
        failed = [o for o in outcomes if o.error is not None]
        commit = (
            a.commit.strip()
            if isinstance(a.commit, str) and a.commit.strip()
            else os.environ.get("GITHUB_SHA", "").strip()
        )
        manifest = {
            "schema": _GROUP_MANIFEST_SCHEMA,
            "commit": commit,
            "run_attempt": run_attempt,
            "status": "failed" if failed else "passed",
            "group": a.group,
            "project": a.project,
            "workers": workers,
            "lanes": [o.name for o in outcomes],
            "passed": [o.name for o in outcomes if o.error is None],
            "failed": [o.name for o in failed],
        }
        manifest_name = f"manifest-{a.group}.json" if a.group else "manifest.json"
        atomic_bytes_write(
            (json.dumps(manifest, sort_keys=True) + "\n").encode("utf-8"),
            bout / manifest_name,
        )
        dt = time.monotonic() - t0
        print(f"system: {len(outcomes)} lane(s) in {dt:.1f}s ({len(failed)} failed)")
        if failed:
            names = ", ".join(o.name for o in failed)
            raise RuntimeError(f"{len(failed)} lane(s) failed: {names}")
    except KeyboardInterrupt:
        print("System tests interrupted.", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, TimeoutError, ValueError) as err:
        print(f"System tests failed: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
