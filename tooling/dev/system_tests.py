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

from tooling.dev import supervisor as sup
from tooling.dev.toolchain import node_executable, validate_toolchain

_DEFAULT_WORKERS = max(1, min(4, (os.cpu_count() or 1) // 2))
_MAX_PORT_ALLOC, _MAX_ATTEMPTS, _FIX_TIMEOUT, _TAIL = 64, 3, 60, 60
_CAPS_S = "POLARS_MAX_THREADS,OMP_NUM_THREADS,OPENBLAS_NUM_THREADS,MKL_NUM_THREADS"
_CAPS = _CAPS_S.split(",")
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
        for name in _CAPS:
            env.setdefault(name, cap)
    rctx = _RunCtx(ctx.root, ctx.web_root, ctx.node, env, ctx.cancel, conc, ctx.project)
    outcomes: list[_LaneOutcome] = []
    ex = ThreadPoolExecutor(max_workers=eff)
    try:
        futs = (
            [ex.submit(_run_primary, rctx, primary_ports, isolate=conc)]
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
                msg = f"system: {o.name} FAILED in {o.seconds:.1f}s\n{o.error}"
                print(msg, file=sys.stderr, flush=True)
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


def web_build_matches_cohort(
    root: Path, cohort: Mapping[str, str] | None = None
) -> bool:
    """Return True iff apps/web/dist metadata matches current repository cohort."""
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
    return all(meta.get(mk) == expected.get(ek) for mk, ek in checks)


def main(argv: Sequence[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _interrupt)
    root = Path(__file__).resolve().parents[2]
    web_root = root / "apps/web"
    if (pnpm := shutil.which("pnpm")) is None:
        print("System tests require pnpm.", file=sys.stderr)
        return 1
    try:
        p = argparse.ArgumentParser(description=__doc__)
        p.add_argument("--lane", action="append", default=[])
        p.add_argument("--workers", type=int, default=_DEFAULT_WORKERS)
        p.add_argument("--project", choices=SUPPORTED_PROJECTS, default="chromium")
        a = p.parse_args(argv)
        if a.workers < 1:
            raise ValueError("--workers must be >= 1")
        run_primary, lanes = _resolve_lanes(a.lane)
        validate_toolchain(root)
        node, (ap, wp) = node_executable(root), _acquire_ports()
        cache_root, bout = root / ".cache/ditto-system", root / "build/system-e2e"
        cache_root.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(bout, ignore_errors=True)
        bout.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(dir=cache_root) as td:
            env = _prepare_env(root, Path(td), bout, ap, wp)
            if os.environ.get("DITTO_REUSE_WEB_BUILD") == "1":
                if not web_build_matches_cohort(root, env):
                    raise ValueError("reused Web build does not match current cohort")
            else:
                _run([pnpm, "run", "build"], web_root, env)
            ctx = _RunCtx(
                root, web_root, node, env, threading.Event(), False, a.project
            )
            outcomes = _execute_lanes(ctx, (ap, wp), run_primary, lanes, a.workers)
        failed = [o for o in outcomes if o.error is not None]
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
