"""Prove sharded evidence cannot lose tests or combine stale coverage."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import coverage
import pytest

import tooling.quality.test_shards as ts
from tooling.quality.test_shards import (
    ShardError,
    _wall,
    parse_junit,
    partition,
    prune_durations,
    refresh_durations,
    select_highest_attempt_shards,
    verify_manifests,
)

_REPO = Path(__file__).resolve().parents[3]


def _inv(files: dict[str, int]) -> list[tuple[str, bool]]:
    return [(f"{n}::test_{i}", i % 2 == 0) for n, c in files.items() for i in range(c)]


def test_partition_affinity_balance_split_and_wall_model() -> None:
    inv = _inv({f"pkg/tests/test_{c}.py": 3 for c in "abcdefgh"})
    durs = {f"pkg/tests/test_{c}.py": 10.0 for c in "abcdefgh"}
    parts = [partition(inv, i, 4, durs) for i in range(4)]
    assert sorted(x for p in parts for x in p) == sorted(inv)
    assert parts == [partition(inv, i, 4, durs) for i in range(4)]

    def _shards_for(ps: list[list[tuple[str, bool]]], pfx: str) -> int:
        return len({s for s, p in enumerate(ps) if any(pfx in x[0] for x in p)})

    for name in durs:
        assert _shards_for(parts, name + "::") == 1

    s_inv = [
        (f"pkg/tests/test_w{i}.py::test_{j}", True) for i in range(6) for j in range(2)
    ]
    s_dur = {
        f"pkg/tests/test_w{i}.py": float(w) for i, w in enumerate((4, 4, 4, 3, 3, 3))
    }
    loads = sorted(
        sum(s_dur[x[0].split("::")[0]] for x in partition(s_inv, i, 3, s_dur))
        for i in range(3)
    )
    assert loads[-1] / loads[0] <= 1.2
    assert (
        _wall(0.0, {"a.py": 400.0}),
        _wall(50.0, {f"f{i}.py": 100.0 for i in range(4)}),
    ) == (400.0, 150.0)

    k_h, k_a, k_b = (
        "pkg/tests/test_huge.py",
        "pkg/tests/test_a#split0.py",
        "pkg/tests/test_b.py",
    )
    big = _inv({k_h: 60, k_a: 2, k_b: 2})
    bp = [partition(big, i, 4, {k_h: 100.0, k_a: 1.0, k_b: 1.0}) for i in range(4)]
    assert sorted(x for p in bp for x in p) == sorted(big)
    assert (
        _shards_for(bp, "test_huge.py::"),
        _shards_for(bp, "test_a#split0.py::"),
    ) == (4, 1)
    small = _inv({"a.py": 4, "b.py": 2})
    assert sorted(x for i in range(2) for x in partition(small, i, 2, {})) == sorted(
        small
    )


def test_refresh_prune_and_verify_manifests_fail_closed(tmp_path: Path) -> None:
    la, lb = (
        tmp_path / "pkg/tests/unit/test_a.py",
        tmp_path / "pkg/tests/unit/test_b.py",
    )
    la.parent.mkdir(parents=True)
    la.write_text("def test_a(): pass\n", "utf-8")
    lb.write_text("def test_b(): pass\n", "utf-8")
    m = tmp_path / "durations.json"
    raw = {
        "pkg/tests/unit/test_a.py": 1.2,
        "pkg/tests/unit/test_b.py": 3.4,
        "pkg/tests/unit/test_gone.py": 9.9,
        "../escape.py": 2.0,
        str(lb.resolve()): 3.0,
    }
    m.write_text(json.dumps(raw), "utf-8")
    kept, removed = prune_durations(m, root=tmp_path)
    assert kept == {"pkg/tests/unit/test_a.py": 1.2, "pkg/tests/unit/test_b.py": 3.4}
    assert set(removed) == {
        "pkg/tests/unit/test_gone.py",
        "../escape.py",
        str(lb.resolve()),
    }

    def _xml(cn: str) -> str:
        return (
            '<testsuites><testsuite tests="1" errors="0" failures="0">'
            f'<testcase classname="{cn}" name="t" time="2.5"/>'
            "</testsuite></testsuites>"
        )

    junit, bad_j = tmp_path / "j.xml", tmp_path / "bad.xml"
    junit.write_text(_xml("pkg.tests.unit.test_a"), "utf-8")
    bad_j.write_text(_xml("nowhere.test_x"), "utf-8")
    m.write_text(json.dumps({"pkg/tests/unit/test_ghost.py": 5.5}), "utf-8")
    assert refresh_durations([str(junit)], m, root=tmp_path) == {
        "pkg/tests/unit/test_a.py": 2.5
    }
    m.write_text(json.dumps({"pkg/tests/unit/test_ghost.py": 5.5}), "utf-8")
    assert refresh_durations([str(junit)], m, root=tmp_path, prune=False) == {
        "pkg/tests/unit/test_ghost.py": 5.5,
        "pkg/tests/unit/test_a.py": 2.5,
    }
    with pytest.raises(ShardError, match="no testcase resolved"):
        refresh_durations([str(bad_j)], m, root=tmp_path)
    with pytest.raises(ShardError, match="does not exist"):
        prune_durations(tmp_path / "missing.json", root=tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ShardError, match="remove every entry"):
        prune_durations(m, root=empty)

    inv = [("a.py::test_a", False), ("b.py::test_b", True)]
    cs = "missing duplicate commit selection inventory coverage status"
    for corr in (None, *cs.split()):
        sd = tmp_path / f"v_{corr}"
        sd.mkdir()
        for idx in range(2):
            data = sd / f".coverage.shard-{idx}"
            data.write_bytes(b"coverage data")
            rep: dict[str, object] = {
                "index": idx,
                "count": 2,
                "commit": "cur",
                "status": "passed",
                "inventory": inv,
                "selected": partition(inv, idx, 2),
                "coverage_sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
            }
            if idx == 1 and corr:
                if corr == "missing":
                    continue
                if corr == "coverage":
                    data.write_bytes(b"changed")
                else:
                    ov = {
                        "duplicate": ("index", 0),
                        "commit": ("commit", "stale"),
                        "selection": ("selected", []),
                        "inventory": ("inventory", [["diff", False]]),
                        "status": ("status", "failed"),
                    }
                    k, v = ov[corr]
                    rep[k] = v
            (sd / f"shard-{idx}.json").write_text(json.dumps(rep), "utf-8")
        if corr:
            with pytest.raises(ShardError):
                verify_manifests(sd, "cur", 2)
        else:
            assert len(verify_manifests(sd, "cur", 2)) == 2


def test_real_shards_and_generated_contract_selection(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\nmarkers=["serial: iso", "capacity: slow"]\n'
        '[tool.coverage.run]\nbranch=true\npatch=["subprocess"]\nsource=["calc"]\n',
        "utf-8",
    )
    (tmp_path / "calc.py").write_text(
        "def classify(n):\n"
        '    if n > 0:\n        return "pos"\n'
        '    if n < 0:\n        return "neg"\n'
        '    return "zero"\n',
        "utf-8",
    )
    (tmp_path / "test_calc.py").write_text(
        "import os, subprocess, sys, pytest\nfrom calc import classify\n"
        "def test_pos():\n"
        '    assert classify(1) == "pos"\n'
        "    code = \"from calc import classify; assert classify(-1) == 'neg'\"\n"
        '    subprocess.run([sys.executable, "-c", code], check=True)\n'
        "@pytest.mark.serial\ndef test_ser():\n"
        '    assert "PYTEST_XDIST_WORKER" not in os.environ\n'
        '    assert classify(0) == "zero"\n'
        '@pytest.mark.capacity\ndef test_cap(): assert classify(2) == "pos"\n',
        "utf-8",
    )
    base_env = {
        k: v for k, v in os.environ.items() if not k.startswith(("COV", "PYTEST_XDIST"))
    }
    env = {
        **base_env,
        "PYTHONPATH": f"{_REPO}{os.pathsep}{tmp_path}",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTEST_PLUGINS": "pytest_cov.plugin,xdist.plugin",
    }
    sh_flags = "-m tooling.quality.test_shards"
    for idx in (0, 1):
        out_a1 = f"build/attempts/backend-shard-{idx}-777-a1"
        c = [
            sys.executable,
            *sh_flags.split(),
            "run",
            "--index",
            str(idx),
            "--count",
            "2",
            "--commit",
            "cur",
            "--run-attempt",
            "1",
            "--output",
            out_a1,
        ]
        subprocess.run(  # noqa: S603 - isolated synthetic suite
            c, cwd=tmp_path, env=env, check=True, capture_output=True, text=True
        )
    combine_cmd = [
        sys.executable,
        *sh_flags.split(),
        "combine",
        "--attempts-dir",
        "build/attempts",
        "--output",
        "build/shards",
        "--count",
        "2",
        "--commit",
        "cur",
        "--max-attempt",
        "1",
    ]
    subprocess.run(  # noqa: S603 - isolated synthetic suite
        combine_cmd, cwd=tmp_path, env=env, check=True, capture_output=True, text=True
    )
    rep = json.loads((tmp_path / "coverage.json").read_text("utf-8"))
    assert (rep["totals"]["missing_lines"], rep["totals"]["missing_branches"]) == (0, 0)

    # Verify pytest_inventory exact-hit and fail-closed-miss selection on dynamically
    # generated parametrized nodeids under xdist (-n 2) in an isolated synthetic suite.
    gen_file = tmp_path / "test_generated_contract_synth.py"
    gen_file.write_text(
        "def pytest_generate_tests(metafunc):\n"
        "    if 'route' in metafunc.fixturenames:\n"
        "        metafunc.parametrize('route', ['GET /healthz', 'GET /items'])\n"
        "def test_generated_endpoint(route):\n"
        "    assert route.startswith('GET /')\n",
        "utf-8",
    )
    sel = tmp_path / "sel.txt"
    sel.write_text(
        "test_generated_contract_synth.py::test_generated_endpoint[GET /healthz]\n",
        "utf-8",
    )
    pt_s = (
        "-m pytest -o addopts= --import-mode=importlib -n 2 -q "
        "--no-cov -p tooling.quality.pytest_inventory"
    )
    cmd = [
        sys.executable,
        *pt_s.split(),
        f"--selection-input={sel}",
        "test_generated_contract_synth.py",
    ]
    ok = subprocess.run(  # noqa: S603 - isolated synthetic suite
        cmd, cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "1 passed" in ok.stdout
    sel.write_text(
        "test_generated_contract_synth.py::missing_generated_case\n", "utf-8"
    )
    bad = subprocess.run(  # noqa: S603 - isolated synthetic suite
        cmd, cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert bad.returncode != 0

    mf = tmp_path / "packages/app/tests/unit/test_m.py"
    mf.parent.mkdir(parents=True)
    mf.write_text("pass\n", "utf-8")
    j1, j2, cls = (
        tmp_path / "j1.xml",
        tmp_path / "j2.xml",
        "packages.app.tests.unit.test_m",
    )
    j1.write_text(
        "<testsuites><testsuite>"
        f'<testcase classname="{cls}.Cls" name="test_a[0]" time="0.2"/>'
        f'<testcase classname="{cls}" name="test_skip" time="9.9"><skipped/></testcase>'
        f'<testcase classname="{cls}" name="test_bad" time="nan?"/>'
        '<testcase classname="nowhere.test_missing" name="test_x" time="9.0"/>'
        "</testsuite></testsuites>",
        "utf-8",
    )
    j2.write_text(
        f'<testsuites><testsuite><testcase classname="{cls}.Cls" name="test_a[0]"'
        ' time="0.8"/></testsuite></testsuites>',
        "utf-8",
    )
    assert parse_junit([j1, j2], tmp_path) == {
        "packages/app/tests/unit/test_m.py": {"Cls.test_a[0]": 0.8}
    }


def test_run_shard_clamps_parallel_workers_to_host_cpus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_nw: list[str] = []

    def _fake_run(*args: str) -> None:
        if "--inventory-output" in args:
            out_idx = args.index("--inventory-output") + 1
            Path(args[out_idx]).write_text(
                json.dumps([["a.py::test_par", False]]), encoding="utf-8"
            )
            return
        n_idx = args.index("-n") + 1
        seen_nw.append(args[n_idx])
        cov_file = Path(os.environ["COVERAGE_FILE"])
        cov_file.write_bytes(b"cov")

    monkeypatch.setattr(ts, "_run", _fake_run)
    for cpu_val, expected in ((1, "1"), (2, "2"), (16, "4"), (None, "4")):
        seen_nw.clear()
        monkeypatch.setattr(os, "cpu_count", lambda v=cpu_val: v)
        ts.run_shard(tmp_path / f"s-{cpu_val}", "abc", 0, 1)
        assert seen_nw == [expected]

    # In-flight child holding un-renamed `.coverage.shard-0.<host>.pid<N>.X*x`
    # across pytest exit (exact CI race from run 51733763277 where CoverageData.write()
    # renames `.X*x` -> `.X*x.H*h` ~150ms after pytest exits) must be awaited and
    # folded in-process via Coverage.combine(strict=False, keep=False) before sealing.
    sample_mod = tmp_path.resolve() / "late_mod.py"
    sample_mod.write_text(
        "def branchy(v):\n    return 'hi' if v > 0 else 'lo'\n", encoding="utf-8"
    )
    spawned_children: list[subprocess.Popen[bytes]] = []

    def _fake_run_with_inflight_child(*args: str) -> None:
        if "--inventory-output" in args:
            out_idx = args.index("--inventory-output") + 1
            Path(args[out_idx]).write_text(
                json.dumps([["a.py::test_par", False]]), encoding="utf-8"
            )
            return
        cov_file = Path(os.environ["COVERAGE_FILE"])
        main_cov = coverage.Coverage(
            data_file=str(cov_file),
            data_suffix=False,
            branch=True,
            source=[str(sample_mod.parent)],
            config_file=False,
        )
        main_cov.start()
        spec = importlib.util.spec_from_file_location("late_mod_parent", sample_mod)
        assert spec is not None
        assert spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert mod.branchy(1) == "hi"
        main_cov.stop()
        main_cov.save()

        child_code = (
            "import coverage, sys, time\n"
            f"cov = coverage.Coverage(data_file={str(cov_file)!r}, data_suffix=True, "
            f"branch=True, source=[{str(sample_mod.parent)!r}], config_file=False)\n"
            "cov.start()\n"
            f"sys.path.insert(0, {str(sample_mod.parent)!r})\n"
            "import late_mod; late_mod.branchy(-1)\n"
            "cov.stop()\n"
            "cov._data._connect()\n"
            "time.sleep(0.2)\n"
            "cov.save()\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", child_code])  # noqa: S603
        spawned_children.append(proc)
        while not list(cov_file.parent.glob(f"{cov_file.name}.*")):
            time.sleep(0.01)
        (cov_file.parent / f"{cov_file.name}.orphan-journal").write_bytes(b"j")
        for arg in args:
            if arg.startswith("--junitxml="):
                Path(arg.removeprefix("--junitxml=")).write_text(
                    "<testsuites/>\n", encoding="utf-8"
                )

    monkeypatch.setattr(ts, "_run", _fake_run_with_inflight_child)
    att_root = tmp_path / "late-attempts"
    shard_dir = att_root / "backend-shard-0-51733-a1"
    try:
        ts.run_shard(shard_dir, "sha-late", 0, 1, run_attempt=1)
    finally:
        for proc in spawned_children:
            proc.wait(timeout=5)
    combined_cov = coverage.Coverage(
        data_file=str(shard_dir / ".coverage.shard-0"),
        data_suffix=False,
        branch=True,
        config_file=False,
    )
    combined_cov.load()
    arcs = sorted(combined_cov.get_data().arcs(str(sample_mod)) or [])
    assert arcs == [(-1, 1), (-1, 2), (1, -1), (2, -1)]
    staged_out = tmp_path / "late-staged"
    assert select_highest_attempt_shards(
        att_root, staged_out, commit="sha-late", count=1, max_attempt=1
    ) == {0: 1}


def test_select_highest_attempt_shards_isolates_attempts_and_blocks_fallback(
    tmp_path: Path,
) -> None:
    inv = [("a.py::test_a", False), ("b.py::test_b", True), ("c.py::test_c", False)]
    attempts_dir = tmp_path / "attempts"
    out_dir = tmp_path / "staged"
    attempts_dir.mkdir()

    def _stage(
        idx: int,
        attempt: int,
        *,
        status: str = "passed",
        commit: str = "sha230",
        cov_bytes: bytes | None = None,
    ) -> Path:
        adir = attempts_dir / f"backend-shard-{idx}-51700-a{attempt}"
        adir.mkdir(parents=True, exist_ok=True)
        payload = (
            cov_bytes if cov_bytes is not None else f"cov-{idx}-a{attempt}".encode()
        )
        cov_path = adir / f".coverage.shard-{idx}"
        cov_path.write_bytes(payload)
        sel = partition(inv, idx, 3, {})
        by_serial = {
            False: [n for n, s in sel if not s],
            True: [n for n, s in sel if s],
        }
        for serial, nodes in by_serial.items():
            if nodes:
                (adir / f"nodes-{idx}-{serial}.txt").write_text(
                    "\n".join(nodes) + "\n", "utf-8"
                )
                (adir / f"junit-{idx}-{serial}.xml").write_text(
                    "<testsuites/>\n", "utf-8"
                )
        rep = {
            "index": idx,
            "count": 3,
            "commit": commit,
            "run_attempt": attempt,
            "status": status,
            "inventory": inv,
            "selected": sel,
            "coverage_sha256": hashlib.sha256(payload).hexdigest(),
        }
        (adir / f"shard-{idx}.json").write_text(json.dumps(rep), "utf-8")
        return adir

    # Symmetric nested directory guard rejects attempts_dir inside out_dir
    # before rmtree(out_dir) can destroy attempts_dir.
    nested_att = out_dir / "nested-attempts"
    nested_att.mkdir(parents=True)
    keep = nested_att / "keep.txt"
    keep.write_text("alive", encoding="utf-8")
    with pytest.raises(ShardError, match="distinct and non-nested"):
        select_highest_attempt_shards(
            nested_att, out_dir, commit="sha230", count=3, max_attempt=2
        )
    assert keep.read_text("utf-8") == "alive"
    keep.unlink()
    nested_att.rmdir()

    # E2 Primary Example: shard 0 failed in attempt 1 (realistic debug artifact)
    # and passed in attempt 2; shards 1 and 2 passed in attempt 1 -> (0@a2, 1@a1, 2@a1).
    s0_dbg_a1 = attempts_dir / "backend-shard-debug-0-51700-a1"
    s0_dbg_a1.mkdir()
    (s0_dbg_a1 / "failed-attempt-0-a1.txt").write_text("failed\n", encoding="utf-8")
    _stage(0, 2, status="passed", cov_bytes=b"fresh-good-cov")
    _stage(1, 1, status="passed")
    _stage(2, 1, status="passed")

    chosen = select_highest_attempt_shards(
        attempts_dir, out_dir, commit="sha230", count=3, max_attempt=2
    )
    assert chosen == {0: 2, 1: 1, 2: 1}
    assert (out_dir / ".coverage.shard-0").read_bytes() == b"fresh-good-cov"
    assert (out_dir / "junit-0-False.xml").is_file()

    # 1. Realistic CI failed debug directory at attempt 2 blocks fallback to passing a1.
    s1_dbg_a2 = attempts_dir / "backend-shard-debug-1-51700-a2"
    s1_dbg_a2.mkdir()
    (s1_dbg_a2 / "failed-attempt-1-a2.txt").write_text("failed\n", encoding="utf-8")
    with pytest.raises(ShardError, match=r"highest attempt 2.*failed"):
        select_highest_attempt_shards(
            attempts_dir, out_dir, commit="sha230", count=3, max_attempt=2
        )
    for child in s1_dbg_a2.iterdir():
        child.unlink()
    s1_dbg_a2.rmdir()

    # 2. Gate directory at a2 with status="failed" blocks fallback to a1.
    _stage(1, 2, status="failed")
    with pytest.raises(ShardError, match="failed, duplicate or stale shard"):
        select_highest_attempt_shards(
            attempts_dir, out_dir, commit="sha230", count=3, max_attempt=2
        )

    def _clear_a2() -> None:
        d = attempts_dir / "backend-shard-1-51700-a2"
        if d.exists():
            for child in d.iterdir():
                child.unlink()
            d.rmdir()

    # 3. Wrong commit on a2 blocks fallback to a1.
    _clear_a2()
    _stage(1, 2, status="passed", commit="wrong-sha")
    with pytest.raises(ShardError, match="failed, duplicate or stale shard"):
        select_highest_attempt_shards(
            attempts_dir, out_dir, commit="sha230", count=3, max_attempt=2
        )

    # 4. Missing JUnit XML or nodes file on a2 blocks fallback to a1.
    _clear_a2()
    s1_a2 = _stage(1, 2, status="passed")
    for jf in s1_a2.glob("junit-*.xml"):
        jf.unlink()
    with pytest.raises(ShardError, match="missing or empty shard junit evidence"):
        select_highest_attempt_shards(
            attempts_dir, out_dir, commit="sha230", count=3, max_attempt=2
        )
