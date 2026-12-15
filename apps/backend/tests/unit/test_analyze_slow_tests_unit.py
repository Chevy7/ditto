"""Unit tests for scripts/analyze_slow_tests.py helper safeguards."""

from __future__ import annotations

from scripts import analyze_slow_tests as mod


def test_threshold_function_budget_normalize_and_all_marked() -> None:
    assert mod.threshold_for("packages/data/tests/unit/test_x.py") == mod.UNIT_THRESHOLD
    assert (
        mod.threshold_for("apps/backend/tests/integration/test_y.py")
        == mod.INTEGRATION_THRESHOLD
    )
    assert mod.threshold_for("apps/backend/tests/e2e/test_z.py") == (
        mod.INTEGRATION_THRESHOLD
    )
    assert mod.function_of("TestCls.test_fn[a-b]") == "TestCls.test_fn"

    assert (
        mod.layer_budget(
            "apps/backend/tests/integration/test_y.py",
            "test_fast[0]",
            {"test_fast"},
            set(),
        )
        == mod.UNIT_THRESHOLD
    )
    assert (
        mod.layer_budget(
            "packages/data/tests/unit/test_x.py",
            "test_slow[0]",
            set(),
            {"test_slow"},
        )
        == mod.INTEGRATION_THRESHOLD
    )
    assert (
        mod.layer_budget(
            "packages/data/tests/unit/test_x.py", "test_plain", set(), set()
        )
        == mod.UNIT_THRESHOLD
    )

    assert mod.normalize_case("a/test_x.py::Cls::test_f[p]") == (
        "a/test_x.py",
        "Cls.test_f[p]",
    )
    assert mod.normalize_case("not_a_node_id") is None

    raw_all = {
        "a/test_x.py::test_full[0]",
        "a/test_x.py::test_full[1]",
        "a/test_x.py::test_partial[0]",
        "a/test_x.py::test_partial[1]",
    }
    raw_marked = {
        "a/test_x.py::test_full[0]",
        "a/test_x.py::test_full[1]",
        "a/test_x.py::test_partial[0]",
    }
    assert mod.all_marked_functions(raw_all, raw_marked) == {
        ("a/test_x.py", "test_full")
    }
