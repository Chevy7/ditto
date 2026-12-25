"""Tests for Playwright system-test harness, port collision retry, and isolation."""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import sys
import threading
from hashlib import sha256
from pathlib import Path

import pytest
from tooling.dev import system_tests as st
from tooling.dev.supervisor import (
    available_port,
    spawn_managed,
    terminate_managed,
    wait_until_listening,
)

_REPO = Path(__file__).resolve().parents[3]


def _ctx(
    root: Path, *, env: dict[str, str] | None = None, project: str = "chromium"
) -> st._RunCtx:
    return st._RunCtx(
        root=root,
        web_root=root / "apps/web",
        node="/toolchain/node",
        env=env or {"DITTO_SYSTEM_OUTPUT_ROOT": str(root / "out")},
        cancel=threading.Event(),
        capture=False,
        project=project,
    )


def test_blackhole_real_socket_timeout_and_lane_registry(tmp_path: Path) -> None:
    port = available_port(0)
    proc = spawn_managed(st._blackhole_command(port), tmp_path, {})
    try:
        wait_until_listening("127.0.0.1", port, proc, timeout=5)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.1)
        try:
            conn.request("GET", "/api/v1/status")
            with pytest.raises(TimeoutError):
                conn.getresponse()
        finally:
            conn.close()
    finally:
        terminate_managed(proc)
    assert proc.poll() is not None

    disk_specs = {p.name for p in (_REPO / "tests/system").glob("*.spec.ts")}
    assert (set(st.PRIMARY_SPECS) | {ln.spec for ln in st.FIXTURE_LANES}) == disk_specs
    assert st._resolve_lanes([]) == (True, list(st.FIXTURE_LANES))
    assert st._resolve_lanes(["primary"]) == (True, [])
    run_p, sel = st._resolve_lanes(
        [
            "backtest-research-loop.spec.ts",
            "phase3-closed-loop",
            "backtest-research-loop",
        ]
    )
    assert (run_p, [ln.name for ln in sel]) == (
        False,
        ["backtest-research-loop", "phase3-closed-loop"],
    )
    with pytest.raises(ValueError, match="unknown system lane"):
        st._resolve_lanes(["nonexistent-lane"])


def test_prepare_env_web_preview_and_playwright_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    (root / "apps/web/dist").mkdir(parents=True)
    (root / "apps/web/dist/index.html").write_text("<html/>", "utf-8")
    (root / "apps/web/dist/ditto-runtime-config.json").write_text(
        '{"apiOrigin":"9999"}', "utf-8"
    )
    (root / "uv.lock").write_bytes(b"lock\n")
    for k, v in (
        ("OPENAI_API_KEY", "s"),
        ("VITE_API_BASE_URL", "https://x"),
        ("DATA_ROOT", "/d"),
    ):
        monkeypatch.setenv(k, v)
    cohort = {
        "DITTO_PRODUCT_VERSION": "1.2.3",
        "DITTO_GIT_SHA": "a" * 40,
        "DITTO_API_CONTRACT_VERSION": "v1",
        "DITTO_API_CONTRACT_SHA256": "b" * 64,
    }
    monkeypatch.setattr(st.sup, "development_cohort_environment", lambda _r: cohort)
    td, bout = tmp_path / "rt", root / "build/system-e2e"
    td.mkdir()
    env = st._prepare_env(root, td, bout, 18101, 18102)
    assert (
        env["DITTO_SYSTEM_API_ORIGIN"],
        env["DITTO_SYSTEM_WEB_ORIGIN"],
        env["DITTO_SYSTEM_OUTPUT_ROOT"],
        env["DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH"],
    ) == (
        "http://127.0.0.1:18101",
        "http://127.0.0.1:18102",
        str(bout),
        sha256(b"lock\n").hexdigest(),
    )
    for blocked in ("OPENAI_API_KEY", "VITE_API_BASE_URL", "DATA_ROOT"):
        assert blocked not in env

    spawned: list[list[str]] = []
    terminated: list[object] = []
    monkeypatch.setattr(
        st, "_spawn_ready", lambda cmd, *_a, **_k: (spawned.append(cmd), object())[1]
    )
    monkeypatch.setattr(st.sup, "terminate_managed", terminated.append)
    ctx, serve = _ctx(root, env=env, project="webkit"), tmp_path / "iso_web"
    with st._web_preview(ctx, serve, 18201, 18202, env, copy=True):
        assert json.loads(
            (serve / "dist/ditto-runtime-config.json").read_text("utf-8")
        ) == {
            "schemaVersion": 1,
            "runtime": "live",
            "apiOrigin": "http://127.0.0.1:18201",
        }
    assert "9999" in (root / "apps/web/dist/ditto-runtime-config.json").read_text(
        "utf-8"
    )
    assert spawned[0][:2] == [
        "/toolchain/node",
        str(root / "apps/web/node_modules/vite/bin/vite.js"),
    ]
    assert len(terminated) == 1

    pw_cmds: list[list[str]] = []
    monkeypatch.setattr(st, "_run", lambda cmd, _r, _e, **_k: pw_cmds.append(cmd))
    st._run_pw(ctx, "cohort.spec.ts", env)
    assert pw_cmds[0][:3] == [
        "/toolchain/node",
        str(root / "node_modules/@playwright/test/cli.js"),
        "test",
    ]
    assert "--project=webkit" in pw_cmds[0]
    ctx.cancel.set()
    with pytest.raises(RuntimeError, match="cancelled"):
        st._run_pw(ctx, "cohort.spec.ts", env)


def test_spawn_ready_port_collision_retry_lanes_sigterm_and_reuse_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind = (
        "import socket,sys,time\ns=socket.socket()\n"
        "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
        "s.bind(('127.0.0.1',int(sys.argv[1]))); s.listen(1); time.sleep(60)\n"
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        taken = holder.getsockname()[1]
        with pytest.raises(st._PortCollision, match=f"port {taken}"):
            st._spawn_ready(
                [sys.executable, "-c", bind, str(taken)],
                tmp_path,
                {},
                port=taken,
                path="/",
                timeout=5,
            )
    with pytest.raises(RuntimeError, match="before readiness") as exc:
        st._spawn_ready(
            [sys.executable, "-c", "import sys; sys.exit(3)"],
            tmp_path,
            {},
            port=available_port(0),
            path="/",
            timeout=5,
        )
    assert not isinstance(exc.value, st._PortCollision)

    lane = st._FixtureLane("app:a", "p-", "a.spec.ts")
    pairs, seen_ports = iter([(18301, 18302), (18303, 18304), (18305, 18306)]), []

    def fake_spawn(
        _c: list[str], _w: Path, _e: dict[str, str], *, port: int, **_k: object
    ) -> object:
        seen_ports.append(port)
        if port == 18301:
            raise st._PortCollision("port 18301 in use")
        return object()

    monkeypatch.setattr(st, "_acquire_ports", lambda: next(pairs))
    monkeypatch.setattr(st, "_spawn_ready", fake_spawn)
    monkeypatch.setattr(st.sup, "terminate_managed", lambda _p: None)
    monkeypatch.setattr(st, "_run_pw", lambda *_a, **_k: None)
    (tmp_path / "apps/web/dist").mkdir(parents=True)
    assert st._run_fixture(_ctx(tmp_path), lane).error is None
    assert seen_ports[:2] == [18301, 18303]

    lanes = (
        st._FixtureLane("a:a", "pa-", "la.spec.ts"),
        st._FixtureLane("b:b", "pb-", "lb.spec.ts"),
    )
    seen_caps: list[tuple[str, str]] = []
    monkeypatch.setattr(
        st,
        "_run_fixture",
        lambda ctx, ln: (
            seen_caps.append(
                (ctx.env["POLARS_MAX_THREADS"], ctx.env["OMP_NUM_THREADS"])
            ),
            st._LaneOutcome(ln.name, 0.1, "boom" if ln.name == "la" else None),
        )[1],
    )
    env = {"DITTO_SYSTEM_OUTPUT_ROOT": str(tmp_path), "OMP_NUM_THREADS": "3"}
    outcomes = st._execute_lanes(
        _ctx(tmp_path, env=env), (18401, 18402), False, lanes, workers=2
    )
    assert (
        {o.name for o in outcomes if o.error},
        {o.name for o in outcomes if not o.error},
    ) == ({"la"}, {"lb"})
    share = str(max(1, (os.cpu_count() or 1) // 2))
    assert seen_caps == [(share, "3"), (share, "3")]
    assert "POLARS_MAX_THREADS" not in env

    handlers: list[object] = []
    monkeypatch.setattr(st.signal, "signal", lambda _s, h: handlers.append(h))
    monkeypatch.setattr(st.shutil, "which", lambda _n: None)
    assert st.main([]) == 1
    assert callable(handlers[0])
    with pytest.raises(KeyboardInterrupt):
        handlers[0](signal.SIGTERM, None)

    monkeypatch.setattr(st.shutil, "which", lambda _n: "/bin/pnpm")
    monkeypatch.setattr(st, "validate_toolchain", lambda _r: None)
    monkeypatch.setattr(st, "node_executable", lambda _r: "/bin/node")
    monkeypatch.setenv("DITTO_REUSE_WEB_BUILD", "1")
    fr = tmp_path / "ws"
    (fr / "apps/web/dist").mkdir(parents=True)
    (fr / "apps/web/dist/ditto-build-metadata.json").write_text(
        '{"gitSha":"stale","productVersion":"0","apiContractVersion":"v1","apiContractSha256":"x"}',
        "utf-8",
    )
    monkeypatch.setattr(
        st,
        "_prepare_env",
        lambda *_a: {
            "DITTO_GIT_SHA": "a" * 40,
            "DITTO_PRODUCT_VERSION": "1.0.0",
            "DITTO_API_CONTRACT_VERSION": "v1",
            "DITTO_API_CONTRACT_SHA256": "b" * 64,
        },
    )
    monkeypatch.setattr(st, "__file__", str(fr / "tooling/dev/system_tests.py"))
    assert st.main(["--lane", "primary"]) == 1


def test_primary_cohort_terminates_blackhole_on_listen_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fr = tmp_path / "ws"
    (fr / "apps/web/dist").mkdir(parents=True)
    bh_killed: list[object] = []
    bh_proc = object()
    monkeypatch.setattr(st, "_spawn_ready", lambda *_a, **_k: object())
    monkeypatch.setattr(st.sup, "spawn_managed", lambda *_a, **_k: bh_proc)
    monkeypatch.setattr(st.sup, "terminate_managed", bh_killed.append)
    monkeypatch.setattr(st, "_run_pw", lambda *_a, **_k: None)

    def _fail_listen(*_a: object, **_k: object) -> None:
        raise TimeoutError("blackhole timeout")

    monkeypatch.setattr(st.sup, "wait_until_listening", _fail_listen)
    with pytest.raises(TimeoutError, match="blackhole timeout"):
        st._run_primary_cohort(_ctx(fr), fr, (18501, 18502), copy=False)
    assert bh_proc in bh_killed


def test_web_build_auto_reuse_verifies_cohort_policy_and_source_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auto-reuse passes only when cohort, policy SHA, and build inputs match."""
    root = tmp_path / "repo"
    (root / "apps/web/src").mkdir(parents=True)
    (root / "apps/web/dist").mkdir(parents=True)
    (root / "contracts/openapi").mkdir(parents=True)
    (root / "contracts/cohorts").mkdir(parents=True)

    (root / "package.json").write_text('{"version":"1.0.0"}\n', "utf-8")
    (root / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", "utf-8")
    (root / "contracts/openapi/v1.json").write_text('{"openapi":"3.1.0"}\n', "utf-8")
    policy_bytes = b'{"minVersion":"1.0.0"}\n'
    policy_sha = sha256(policy_bytes).hexdigest()
    (root / "contracts/cohorts/compatibility-policy.json").write_bytes(policy_bytes)
    (root / "contracts/cohorts/compatibility-policy.sha256").write_text(
        f"{policy_sha}  compatibility-policy.json\n", "utf-8"
    )
    src_file = root / "apps/web/src/index.tsx"
    src_file.write_text("export const v = 1;\n", "utf-8")

    cohort = {
        "DITTO_GIT_SHA": "a" * 40,
        "DITTO_PRODUCT_VERSION": "1.0.0",
        "DITTO_API_CONTRACT_VERSION": "v1",
        "DITTO_API_CONTRACT_SHA256": "b" * 64,
    }
    meta = {
        "gitSha": cohort["DITTO_GIT_SHA"],
        "productVersion": cohort["DITTO_PRODUCT_VERSION"],
        "apiContractVersion": cohort["DITTO_API_CONTRACT_VERSION"],
        "apiContractSha256": cohort["DITTO_API_CONTRACT_SHA256"],
        "compatibilityPolicy": {"policySha256": policy_sha},
    }

    build_calls: list[list[str]] = []

    def fake_run(cmd: list[str], _cwd: Path, _env: object) -> None:
        build_calls.append(cmd)
        dist = root / "apps/web/dist"
        (dist / "assets").mkdir(parents=True, exist_ok=True)
        for stale in (dist / "assets").iterdir():
            if stale.is_symlink() or stale.is_file():
                stale.unlink()
        (dist / "ditto-build-metadata.json").write_text(json.dumps(meta), "utf-8")
        (dist / "index.html").write_text("<html>ok</html>", "utf-8")
        (dist / "assets/app-main.js").write_text("console.log('v1');\n", "utf-8")
        (dist / "assets/app-main.css").write_text("body{margin:0}\n", "utf-8")

    monkeypatch.setattr(st, "_run", fake_run)

    # First run with DITTO_REUSE_WEB_BUILD=auto builds and records fingerprint.
    monkeypatch.setenv("DITTO_REUSE_WEB_BUILD", "auto")
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert len(build_calls) == 1
    assert st.web_build_matches_cohort(root, cohort) is True
    assert st.web_build_reusable(root, cohort) is True

    # Second run with identical inputs reuses without calling pnpm build.
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert len(build_calls) == 1

    # Uncommitted edit to apps/web/src invalidates auto-reuse even with same HEAD SHA.
    src_file.write_text("export const v = 2;\n", "utf-8")
    assert st.web_build_reusable(root, cohort) is False
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert len(build_calls) == 2

    # Reverting apps/web/src back after a dirty build also invalidates auto-reuse.
    src_file.write_text("export const v = 1;\n", "utf-8")
    assert st.web_build_reusable(root, cohort) is False

    # Explicit DITTO_REUSE_WEB_BUILD=0 forces rebuild even when reusable.
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert len(build_calls) == 3
    assert st.web_build_reusable(root, cohort) is True
    monkeypatch.setenv("DITTO_REUSE_WEB_BUILD", "0")
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert len(build_calls) == 4

    # Policy file drift fails cohort check even when 4 base keys match.
    (root / "contracts/cohorts/compatibility-policy.json").write_text(
        '{"minVersion":"2.0.0"}\n', "utf-8"
    )
    assert st.web_build_matches_cohort(root, cohort) is False

    # Missing/empty keys never falsely match None == None.
    assert st.web_build_matches_cohort(root, {"DITTO_GIT_SHA": ""}) is False

    # Re-establish clean auto-reusable baseline, then verify full dist tree checks.
    monkeypatch.setenv("DITTO_REUSE_WEB_BUILD", "auto")
    (root / "contracts/cohorts/compatibility-policy.json").write_bytes(policy_bytes)
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert st.web_build_reusable(root, cohort) is True

    # Dynamic runtime config writes do NOT invalidate immutable dist reuse.
    (root / "apps/web/dist/ditto-runtime-config.json").write_text(
        '{"apiOrigin":"http://127.0.0.1:19001"}\n', "utf-8"
    )
    assert st.web_build_reusable(root, cohort) is True

    # 1. Single-byte JS chunk mutation (metadata + index.html unchanged) invalidates.
    js_chunk = root / "apps/web/dist/assets/app-main.js"
    js_chunk.write_text("console.log('v2');\n", "utf-8")
    assert st.web_build_reusable(root, cohort) is False
    before_n = len(build_calls)
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert len(build_calls) == before_n + 1
    assert st.web_build_reusable(root, cohort) is True

    # 2. Stray extra chunk in dist/assets invalidates reuse.
    rogue = root / "apps/web/dist/assets/rogue.js"
    rogue.write_text("alert(1);\n", "utf-8")
    assert st.web_build_reusable(root, cohort) is False
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert st.web_build_reusable(root, cohort) is True

    # 3. Deleted CSS chunk invalidates reuse.
    (root / "apps/web/dist/assets/app-main.css").unlink()
    assert st.web_build_reusable(root, cohort) is False
    st._prepare_web_build(root, root / "apps/web", "/bin/pnpm", cohort)
    assert st.web_build_reusable(root, cohort) is True

    # 4. Symlink inside dist/assets invalidates reuse fail-closed.
    outside = tmp_path / "outside.js"
    outside.write_text("console.log('v1');\n", "utf-8")
    js_chunk.unlink()
    js_chunk.symlink_to(outside)
    assert st.web_build_reusable(root, cohort) is False


def test_system_e2e_groups_partition_isolation_and_fail_fast_annotations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    st.validate_system_e2e_groups()
    all_lanes = [ln for grp in st.SYSTEM_E2E_GROUPS for ln in grp.lanes]
    assert len(all_lanes) == len(set(all_lanes)) == 1 + len(st.FIXTURE_LANES)
    assert set(all_lanes) == {"primary"} | {ln.name for ln in st.FIXTURE_LANES}
    assert {".vitest-reports", ".vitest-manifests"} <= st._WEB_SKIP_DIRS

    run_p, lanes_p, w_p = st.resolve_group("primary")
    assert (run_p, lanes_p, w_p) == (True, [], 1)

    run_m, lanes_m, w_m = st.resolve_group("markets-perf")
    assert run_m is False
    assert w_m == 1
    assert "today-markets-v2" in [ln.name for ln in lanes_m]

    with pytest.raises(ValueError, match="unknown system group"):
        st.resolve_group("no-such-group")

    # --group and --lane are mutually exclusive, and workers=1 groups reject overrides.
    monkeypatch.setattr(st.shutil, "which", lambda _n: "/bin/pnpm")
    assert st.main(["--group", "primary", "--lane", "primary"]) == 1
    assert "mutually exclusive" in capsys.readouterr().err
    assert st.main(["--group", "markets-perf", "--workers", "2"]) == 1
    assert "requires workers=1 isolation" in capsys.readouterr().err

    # --group + --commit writes group manifest and releases ports if build fails.
    fr = tmp_path / "ws"
    (fr / "apps/web/dist").mkdir(parents=True)
    monkeypatch.setattr(st, "__file__", str(fr / "tooling/dev/system_tests.py"))
    monkeypatch.setattr(st, "validate_toolchain", lambda _r: None)
    monkeypatch.setattr(st, "node_executable", lambda _r: "/bin/node")
    monkeypatch.setattr(st, "_prepare_env", lambda *_a: {})
    monkeypatch.setattr(st, "_prepare_web_build", lambda *_a: None)
    monkeypatch.setattr(
        st,
        "_execute_lanes",
        lambda *_a: [st._LaneOutcome("primary", 1.2, None)],
    )
    assert st.main(["--group", "primary", "--commit", "cafebabe"]) == 0
    manifest_path = fr / "build/system-e2e/manifest-primary.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    assert manifest == {
        "commit": "cafebabe",
        "failed": [],
        "group": "primary",
        "lanes": ["primary"],
        "passed": ["primary"],
        "project": "chromium",
        "run_attempt": 1,
        "schema": "ditto.system-e2e-group.v1",
        "status": "passed",
        "workers": 1,
    }
    # If _prepare_web_build raises, reserved ports must be released from _RESERVED.
    monkeypatch.setattr(
        st,
        "_prepare_web_build",
        lambda *_a: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    before_ports = set(st._RESERVED)
    assert st.main(["--group", "primary"]) == 1
    assert before_ports == set(st._RESERVED)

    # Fail-fast GitHub Actions ::error:: annotation extracts meaningful Playwright
    # error line and truncates BEFORE percent-escaping.
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    capsys.readouterr()
    pw_err = (
        "command failed (1): playwright test\n"
        "Running 1 test using 1 worker\n"
        f"Error: {'x' * 189}100% failed\n"
    )
    st._emit_lane_failure(st._LaneOutcome("today-markets-v2", 12.3, pw_err), "chromium")
    captured = capsys.readouterr()
    assert "repro: task test-system -- --lane today-markets-v2 --workers 1" in (
        captured.err
    )
    assert "::error title=system-e2e (today-markets-v2)::" in captured.out
    assert "Error: " in captured.out
    assert "100%25" in captured.out
    assert not captured.out.rstrip().endswith("%2")
    assert "\n" not in captured.out.strip()


def test_system_tests_consumes_local_concurrency_budget_and_preserves_group_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fr = tmp_path / "ws"
    (fr / "apps/web/dist").mkdir(parents=True)
    monkeypatch.setattr(st, "__file__", str(fr / "tooling/dev/system_tests.py"))
    monkeypatch.setattr(st.shutil, "which", lambda _n: "/bin/pnpm")
    monkeypatch.setattr(st, "validate_toolchain", lambda _r: None)
    monkeypatch.setattr(st, "node_executable", lambda _r: "/bin/node")
    monkeypatch.setattr(st, "_prepare_env", lambda *_a: {})
    monkeypatch.setattr(st, "_prepare_web_build", lambda *_a: None)

    real_execute_lanes = st._execute_lanes
    seen_workers: list[int] = []

    def _capture_exec(
        _ctx: st._RunCtx,
        _ports: tuple[int, int],
        _run_primary: bool,
        _lanes: list[st._FixtureLane],
        workers: int,
    ) -> list[st._LaneOutcome]:
        seen_workers.append(workers)
        return [st._LaneOutcome("primary", 0.5, None)]

    monkeypatch.setattr(st, "_execute_lanes", _capture_exec)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.delenv("DITTO_LOCAL_SYSTEM_WORKERS", raising=False)

    # 8-core local default follows LocalConcurrencyBudget (2 workers, not 4).
    assert st.main([]) == 0
    assert seen_workers[-1] == 2

    # DITTO_LOCAL_SYSTEM_WORKERS overrides the ungrouped local default.
    monkeypatch.setenv("DITTO_LOCAL_SYSTEM_WORKERS", "3")
    assert st.main([]) == 0
    assert seen_workers[-1] == 3

    # Explicit --workers CLI flag overrides env budget.
    assert st.main(["--workers", "1"]) == 0
    assert seen_workers[-1] == 1

    # Serial perf group (markets-perf) enforces workers=1 even when env budget is 3.
    assert st.main(["--group", "markets-perf"]) == 0
    assert seen_workers[-1] == 1

    # Single-worker _execute_lanes still runs primary in isolated dist copy so
    # apps/web/dist/ditto-runtime-config.json is never mutated in place.
    seen_isolate: list[bool] = []
    monkeypatch.setattr(
        st,
        "_run_primary",
        lambda _ctx, _ports, *, isolate=False: (
            seen_isolate.append(isolate) or st._LaneOutcome("primary", 0.1, None)
        ),
    )
    ctx_one = st._RunCtx(
        fr,
        fr / "apps/web",
        "/bin/node",
        {},
        st.threading.Event(),
        False,
        "chromium",
    )
    outcomes = real_execute_lanes(ctx_one, (18100, 18101), True, [], 1)
    assert len(outcomes) == 1
    assert outcomes[0].error is None
    assert seen_isolate == [True]


def test_system_e2e_groups_selects_highest_attempt_and_blocks_failed_fallback(
    tmp_path: Path,
) -> None:
    from tooling.ci import system_e2e_groups as seg

    attempts_dir = tmp_path / "e2e-attempts"
    out_dir = tmp_path / "e2e-staged"
    attempts_dir.mkdir()

    def _stage_group(
        g: seg.LaneGroup,
        attempt: int,
        *,
        status: str = "passed",
        commit: str = "sha230",
        failed: list[str] | None = None,
    ) -> None:
        gdir = attempts_dir / f"system-e2e-manifest-{g.name}-51700-a{attempt}"
        gdir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": seg.SCHEMA,
            "commit": commit,
            "run_attempt": attempt,
            "status": status,
            "group": g.name,
            "project": "chromium",
            "workers": g.workers,
            "lanes": list(g.lanes),
            "passed": [] if failed else list(g.lanes),
            "failed": failed or [],
        }
        (gdir / f"manifest-{g.name}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )

    # E2 Primary: decision-factors failed in attempt 1 and passed in attempt 2;
    # remaining 3 groups passed in attempt 1.
    for grp in seg.SYSTEM_E2E_GROUPS:
        if grp.name == "decision-factors":
            _stage_group(grp, 1, status="failed", failed=[grp.lanes[0]])
            _stage_group(grp, 2, status="passed")
        else:
            _stage_group(grp, 1, status="passed")

    rc = seg.main(
        [
            "verify",
            "--attempts-dir",
            str(attempts_dir),
            "--dir",
            str(out_dir),
            "--commit",
            "sha230",
            "--max-attempt",
            "2",
        ]
    )
    assert rc == 0

    # E2 Adjacent Boundary: if markets-perf has passing attempt 1 AND failed attempt 2,
    # verify MUST fail closed (exit 1) and NEVER fall back to attempt 1!
    mp_grp = seg.GROUPS_BY_NAME["markets-perf"]
    _stage_group(mp_grp, 2, status="failed", failed=["today-markets-v2"])
    assert (
        seg.main(
            [
                "verify",
                "--attempts-dir",
                str(attempts_dir),
                "--dir",
                str(out_dir),
                "--commit",
                "sha230",
                "--max-attempt",
                "2",
            ]
        )
        == 1
    )
