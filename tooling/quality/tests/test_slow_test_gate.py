"""Tests for duration budgets, JUnit parsing, and bounded pytest collection."""

from __future__ import annotations

from pathlib import Path

from tooling.quality import slow_test_gate as gate


def _junit(cases: list[tuple[str, str, str, bool]]) -> str:
    body = "".join(
        f'<testcase classname="{c}" name="{n}" time="{s}">'
        f"{'<skipped/>' if k else ''}</testcase>"
        for c, n, s, k in cases
    )
    return f"<testsuites><testsuite>{body}</testsuite></testsuites>"


def test_budget_normalization_marker_precedence_parse_junit_and_collect(
    tmp_path: Path,
) -> None:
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

    ct = tmp_path / "test_c.py"
    ct.write_text("import pytest\n@pytest.mark.unit\ndef test_ok(): pass\n", "utf-8")
    assert any(
        i.endswith("test_c.py::test_ok")
        for i in gate.collect_ids([str(ct)], "unit", cwd=tmp_path)
    )
    assert gate.collect_ids([str(ct)], "nonexistent_marker_xyz", cwd=tmp_path) == set()
