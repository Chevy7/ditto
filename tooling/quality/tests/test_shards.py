"""Prove sharded evidence cannot lose tests or combine stale coverage."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tooling.quality.test_shards import (
    ShardError,
    _wall,
    partition,
    prune_durations,
    refresh_durations,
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
    for name in durs:
        assert (
            len(
                {
                    s
                    for s, p in enumerate(parts)
                    if any(x[0].startswith(name + "::") for x in p)
                }
            )
            == 1
        )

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

    big = _inv(
        {
            "pkg/tests/test_huge.py": 60,
            "pkg/tests/test_a#split0.py": 2,
            "pkg/tests/test_b.py": 2,
        }
    )
    bd = {
        "pkg/tests/test_huge.py": 100.0,
        "pkg/tests/test_a#split0.py": 1.0,
        "pkg/tests/test_b.py": 1.0,
    }
    bp = [partition(big, i, 4, bd) for i in range(4)]
    assert sorted(x for p in bp for x in p) == sorted(big)
    assert (
        len({s for s, p in enumerate(bp) if any("test_huge.py::" in x[0] for x in p)})
        == 4
    )
    assert (
        len(
            {
                s
                for s, p in enumerate(bp)
                if any("test_a#split0.py::" in x[0] for x in p)
            }
        )
        == 1
    )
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
    for corr in (
        None,
        "missing",
        "duplicate",
        "commit",
        "selection",
        "inventory",
        "coverage",
        "status",
    ):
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
        '[tool.coverage.run]\nbranch=true\nsource=["calc"]\n',
        "utf-8",
    )
    (tmp_path / "calc.py").write_text(
        'def classify(n):\n    return "pos" if n > 0 else "other"\n', "utf-8"
    )
    (tmp_path / "test_calc.py").write_text(
        "import os, pytest\nfrom calc import classify\n"
        'def test_pos(): assert classify(1) == "pos"\n'
        "@pytest.mark.serial\ndef test_ser():\n"
        '    assert "PYTEST_XDIST_WORKER" not in os.environ\n'
        '    assert classify(0) == "other"\n'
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
    sh_tail = "--count 2 --commit cur --output build/shards"
    for mode, idx in (("run", 0), ("run", 1), ("capacity", 0), ("combine", 0)):
        c = [
            sys.executable,
            *sh_flags.split(),
            mode,
            "--index",
            str(idx),
            *sh_tail.split(),
        ]
        subprocess.run(  # noqa: S603 - isolated synthetic suite
            c, cwd=tmp_path, env=env, check=True, capture_output=True, text=True
        )
    rep = json.loads((tmp_path / "coverage.json").read_text("utf-8"))
    assert (rep["totals"]["missing_lines"], rep["totals"]["missing_branches"]) == (0, 0)

    tf = "apps/backend/tests/contract/test_openapi_conformance.py"
    sel = tmp_path / "sel.txt"
    sel.write_text(f"{tf}::test_all_get_endpoints_conform_to_openapi[GET /]\n", "utf-8")
    cenv = {**base_env, "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring"}
    pt_s = (
        "-m pytest -o addopts= --import-mode=importlib -n 2 -q "
        "--no-cov -p tooling.quality.pytest_inventory"
    )
    cmd = [sys.executable, *pt_s.split(), f"--selection-input={sel}", tf]
    ok = subprocess.run(  # noqa: S603
        cmd, cwd=_REPO, env=cenv, capture_output=True, text=True, check=False
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "1 passed" in ok.stdout
    sel.write_text(f"{tf}::missing_generated_case\n", "utf-8")
    bad = subprocess.run(  # noqa: S603
        cmd, cwd=_REPO, env=cenv, capture_output=True, text=True, check=False
    )
    assert bad.returncode != 0
