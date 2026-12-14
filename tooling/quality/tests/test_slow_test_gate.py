"""Tests for duration budgets, JUnit parsing, marker dump reuse, and --report mode."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tooling.quality import slow_test_gate as gate

_GIT = shutil.which("git") or "git"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run([_GIT, *args], cwd=cwd, check=True, capture_output=True)  # noqa: S603


def _junit(cases: list[tuple[str, str, str, bool]]) -> str:
    body = "".join(
        f'<testcase classname="{c}" name="{n}" time="{s}">'
        f"{'<skipped/>' if k else ''}</testcase>"
        for c, n, s, k in cases
    )
    return f"<testsuites><testsuite>{body}</testsuite></testsuites>"


def test_budget_normalization_marker_precedence_and_parse_junit(tmp_path: Path) -> None:
    assert gate.threshold_for("packages/a/tests/unit/test_x.py") == gate.UNIT_THRESHOLD
    assert (
        gate.threshold_for("packages/a/tests/integration/test_x.py")
        == gate.INTEGRATION_THRESHOLD
    )
    assert (
        gate.threshold_for("apps/backend/tests/e2e/test_x.py")
        == gate.INTEGRATION_THRESHOLD
    )
    assert gate.function_of("Cls.test_fn[a-1]") == "Cls.test_fn"
    assert gate.normalize_case("a/test_x.py::Cls::test_f[1]") == (
        "a/test_x.py",
        "Cls.test_f[1]",
    )
    assert gate.normalize_case("not-a-node") is None
    assert (
        gate.layer_budget(
            "packages/a/tests/integration/test_x.py",
            "test_fast[0]",
            {"test_fast"},
            set(),
        )
        == gate.UNIT_THRESHOLD
    )
    assert (
        gate.layer_budget(
            "packages/a/tests/unit/test_x.py", "test_db", set(), {"test_db"}
        )
        == gate.INTEGRATION_THRESHOLD
    )
    raw_all = {
        "a/test_x.py::test_a[1]",
        "a/test_x.py::test_a[2]",
        "a/test_x.py::test_b",
    }
    assert gate.all_marked_functions(
        raw_all, {"a/test_x.py::test_a[1]", "a/test_x.py::test_b"}
    ) == {("a/test_x.py", "test_b")}

    f = tmp_path / "packages/app/tests/unit/test_m.py"
    f.parent.mkdir(parents=True)
    f.write_text("pass\n", "utf-8")
    j1, j2 = tmp_path / "j1.xml", tmp_path / "j2.xml"
    j1.write_text(
        _junit(
            [
                ("packages.app.tests.unit.test_m.Cls", "test_a[0]", "0.2", False),
                ("packages.app.tests.unit.test_m", "test_skip", "9.9", True),
                ("packages.app.tests.unit.test_m", "test_bad", "nan?", False),
                ("nowhere.test_missing", "test_x", "9.0", False),
            ]
        ),
        "utf-8",
    )
    j2.write_text(
        _junit([("packages.app.tests.unit.test_m.Cls", "test_a[0]", "0.8", False)]),
        "utf-8",
    )
    assert gate.parse_junit([j1, j2], tmp_path) == {
        "packages/app/tests/unit/test_m.py": {"Cls.test_a[0]": 0.8}
    }


def test_main_enforces_budgets_markers_report_and_collect_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for a in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(repo, *a)
    (repo / "README.md").write_text("hi\n", "utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    _git(repo, "checkout", "-qb", "feat")
    tf = repo / "packages/app/tests/unit/test_slow.py"
    tf.parent.mkdir(parents=True)
    tf.write_text("def test_a(): pass\ndef test_b(): pass\n", "utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "add test")

    jpath = repo / "junit-0.xml"
    jpath.write_text(
        _junit(
            [
                ("packages.app.tests.unit.test_slow", "test_a", "1.2", False),
                ("packages.app.tests.unit.test_slow", "test_b", "0.9", False),
            ]
        ),
        "utf-8",
    )
    base_argv = ["--junit-glob", "junit-*.xml", "--base", "main", "--root", str(repo)]
    assert gate.main(base_argv) == 1
    assert "exceeded budget" in capsys.readouterr().out
    assert gate.main([*base_argv, "--report"]) == 0
    assert "advisory" in capsys.readouterr().out

    def forbid_collect(*_a: object, **_k: object) -> set[str]:
        raise AssertionError("collect_ids must not run when --markers is given")

    monkeypatch.setattr(gate, "collect_ids", forbid_collect)
    markers = repo / "markers.json"
    markers.write_text(
        json.dumps(
            {
                "packages/app/tests/unit/test_slow.py::test_a": ["slow"],
                "packages/app/tests/unit/test_slow.py::test_b": ["integration"],
            }
        ),
        "utf-8",
    )
    assert gate.main([*base_argv, "--markers", str(markers)]) == 0

    markers.write_text("{bad", "utf-8")
    with pytest.raises(gate.EvidenceError):
        gate.main([*base_argv, "--markers", str(markers)])
    assert gate.main([*base_argv, "--markers", str(markers), "--report"]) == 0
    assert "analysis unavailable" in capsys.readouterr().out
    jpath.unlink()
    assert gate.main(base_argv) == 1

    monkeypatch.undo()
    tf.write_text(
        "import pytest\n@pytest.mark.slow\ndef test_a(): pass\n"
        "@pytest.mark.integration\ndef test_b(): pass\n",
        "utf-8",
    )
    jpath.write_text(
        _junit(
            [
                ("packages.app.tests.unit.test_slow", "test_a", "2.0", False),
                ("packages.app.tests.unit.test_slow", "test_b", "1.5", False),
            ]
        ),
        "utf-8",
    )
    assert gate.main(base_argv) == 0
    ct = tmp_path / "test_c.py"
    ct.write_text("import pytest\n@pytest.mark.unit\ndef test_ok(): pass\n", "utf-8")
    assert any(
        i.endswith("test_c.py::test_ok")
        for i in gate.collect_ids([str(ct)], "unit", cwd=tmp_path)
    )
    assert gate.collect_ids([str(ct)], "nonexistent_marker_xyz", cwd=tmp_path) == set()
