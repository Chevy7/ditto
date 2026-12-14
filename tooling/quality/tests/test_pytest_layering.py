"""Directory layering rule: component-exact, priority-stable, entry-stable."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tooling.quality.pytest_layering import layer_markers_for

REPO_ROOT = Path(__file__).resolve().parents[3]
_TREE_FILES = {
    "packages/alpha/tests/unit/test_a.py": "def test_1(): assert True\n",
    "packages/alpha/tests/integration/test_b.py": "def test_2(): assert True\n",
    "packages/data/tests/integration/test_g.py": "def test_7(): assert True\n",
    "packages/beta/tests/unit/deep/test_c.py": "def test_3(): assert True\n",
    "apps/backend/tests/contract/test_d.py": "def test_4(): assert True\n",
    "apps/backend/tests/e2e/test_e.py": "def test_5(): assert True\n",
    "tooling/demo/tests/test_f.py": "def test_6(): assert True\n",
}


def test_layer_markers_priority_ancestors_and_serial_opt_out() -> None:
    r = Path("/repo")
    for rel, exp in (
        ("packages/data/tests/unit/storage/test_x.py", ("unit",)),
        ("packages/data/tests/integration/test_x.py", ("integration",)),
        ("packages/data/tests/integration/a/b/test_x.py", ("integration",)),
        ("packages/application/tests/integration/test_x.py", ("integration",)),
        ("packages/backtest/tests/integration/test_x.py", ("integration",)),
        ("packages/execution/tests/integration/p/test_x.py", ("integration",)),
        ("packages/platform/tests/integration/test_x.py", ("integration",)),
        ("packages/strategy/tests/integration/a/test_x.py", ("integration",)),
        ("packages/kernel/tests/integration/test_x.py", ("integration", "serial")),
        ("packages/data-x/tests/integration/test_x.py", ("integration", "serial")),
        ("packages/data/tests/integration-x/test_x.py", ("unit",)),
        ("packages/data/tests/unit/integration/test_x.py", ("integration", "serial")),
        ("apps/backend/tests/contract/test_x.py", ("integration",)),
        ("apps/backend/tests/e2e/test_x.py", ("e2e",)),
        ("apps/backend/tests/registry/test_x.py", ("unit",)),
        ("tooling/quality/tests/test_x.py", ("unit",)),
        ("x/tests/unit/test_x_integration.py", ("unit",)),
    ):
        assert layer_markers_for(r / rel, r) == exp, rel
    assert layer_markers_for(
        Path("/tmp/integration/ditto/packages/kernel/tests/unit/test_x.py"),
        Path("/checkouts/ditto"),
    ) == ("unit",)
    assert layer_markers_for(
        Path("/tmp/tests/integration/ditto/scripts/ops/test_x.py"),
        Path("/tmp/tests/integration/ditto"),
    ) == ("unit",)


def test_real_repo_serial_audit_and_entry_stability(tmp_path: Path) -> None:
    files = sorted(
        {
            *REPO_ROOT.glob("packages/*/tests/integration/**/test_*.py"),
            *REPO_ROOT.glob("apps/*/tests/integration/**/test_*.py"),
        }
    )
    assert files
    aud_names = "application backtest data execution platform strategy"
    lifted, serial_owners, aud_set = set(), set(), set(aud_names.split())
    audited = tuple(f"packages/{p}/tests/integration/" for p in aud_set)
    for path in files:
        marks = layer_markers_for(path, REPO_ROOT)
        rel = path.relative_to(REPO_ROOT).as_posix()
        owner = rel.split("/", 2)[1]
        if rel.startswith(audited):
            assert marks == ("integration",), rel
            lifted.add(owner)
        else:
            assert marks == ("integration", "serial"), rel
            serial_owners.add(owner)
    assert (lifted, serial_owners) == (aud_set, {"backend"})

    root = tmp_path / "repo"
    root.mkdir()
    (root / "conftest.py").write_text(
        'pytest_plugins = ["tooling.quality.pytest_layering"]\n', "utf-8"
    )
    for rel, body in _TREE_FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, "utf-8")
    (root / "packages/data/tests/integration/test_opt_in.py").write_text(
        "import pytest\n@pytest.mark.serial\ndef test_in(): assert True\n", "utf-8"
    )

    ex = os.environ.get("PYTHONPATH")
    pyp = f"{REPO_ROOT}{os.pathsep}{ex}" if ex else str(REPO_ROOT)

    def _collect(args: list[str], dump: Path) -> dict[str, list[str]]:
        tail = "-p tooling.quality.pytest_inventory --collect-only -q --no-header"
        cmd = [sys.executable, "-m", "pytest", *args, *tail.split()]
        env = {**os.environ, "PYTHONPATH": pyp, "MARKER_DUMP": str(dump)}
        proc = subprocess.run(  # noqa: S603 - fixed pytest invocation
            cmd,
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(dump.read_text("utf-8"))

    entries = (
        ("single", ["packages/alpha/tests/integration/test_b.py"]),
        ("owner", ["packages/alpha/tests"]),
        ("full", []),
        ("shard", ["-o", "addopts=", "--import-mode=importlib", "-m", "not snapshot"]),
    )
    dumps = {nm: _collect(args, tmp_path / f"{nm}.json") for nm, args in entries}
    ref = dumps["full"]
    assert len(ref) == len(_TREE_FILES) + 1
    for nm, dump in dumps.items():
        shared = set(dump) & set(ref)
        assert shared, nm
        assert all(dump[nid] == ref[nid] for nid in shared), nm
    assert {"integration", "serial"} <= set(
        next(v for k, v in ref.items() if "test_opt_in.py::" in k)
    )
