from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml


def test_artifact_dag_and_readonly_env_guard(tmp_path: Path) -> None:
    task = shutil.which("task")
    assert task is not None
    root = Path(__file__).resolve().parents[3]
    doc = yaml.safe_load((root / "Taskfile.yml").read_text())
    (tmp_path / "leaf.py").write_text(
        "import sys\nfrom pathlib import Path\nn = sys.argv[1]\n"
        "with Path('order').open('a') as f: f.write(n + '\\n')\n"
        "if n == 'web-build': Path('built').touch()\n"
        "if n == 'artifact-gate': assert Path('built').is_file()\n"
        "if Path('fail').exists() and n == 'web-lint': sys.exit(17)\n"
    )
    for nm, defn in doc["tasks"].items():
        defn.pop("dir", None)
        defn.pop("preconditions", None)
        defn["cmds"] = [
            c if isinstance(c, dict) else f"{json.dumps(sys.executable)} leaf.py {nm}"
            for c in defn["cmds"]
        ]
    (tmp_path / "Taskfile.yml").write_text(yaml.safe_dump(doc))
    for fails in (True, False, False):
        (tmp_path / "fail").touch() if fails else (tmp_path / "fail").unlink(
            missing_ok=True
        )
        (tmp_path / "order").unlink(missing_ok=True)
        res = subprocess.run(
            [task, "artifact-gate"], cwd=tmp_path, capture_output=True, check=False
        )
        order = (tmp_path / "order").read_text().splitlines()
        if fails:
            assert res.returncode != 0
            assert "web-build" not in order
            assert "artifact-gate" not in order
        else:
            assert res.returncode == 0, res.stderr
            assert order.index("web-build") < order.index("artifact-gate")

    ro = tmp_path / "ro"
    ro.mkdir()
    shutil.copyfile(root / "Taskfile.yml", ro / "Taskfile.yml")
    for nm in ("check", "toolchain-check", "lint", "python-environment-check"):
        r = subprocess.run(
            [task, nm], cwd=ro, capture_output=True, text=True, check=False
        )
        assert r.returncode != 0
        assert "Python environment is missing" in r.stderr
        assert not (ro / ".venv").exists()
