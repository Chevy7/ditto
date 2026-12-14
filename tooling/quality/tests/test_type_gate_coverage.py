"""Pin Astral ty type-gate coverage and platform lock invariants (#539 / local-180).

本守卫钉死六件事：
1. ``ty.tests.toml`` 的 ``[src].include`` 为字面目录清单且与磁盘 18 个 tests 目录一致；
2. ``ty.tests.toml`` 不含通配符、不挂任何 baseline（防存量债回潮）；
3. 生产门 ``[tool.ty.src].include`` 显式覆盖全部 workspace 包 ``src``、
   ``apps/backend/src``、5 个 ``tooling/*`` 与核心 ``scripts/``；
4. 生产门强制关闭无用/宽泛 ignore 注释，并对 ``packages/*/src/**`` 启用额外严格规则；
5. Ruff 显式启用 ``ISC001`` / ``ISC002`` 承接隐式字符串拼接检查；
6. 已退役的 ``pyright.tests.json``、陈旧 ``typings/`` 与 ``win32`` 锁标记不再回潮。
"""

from __future__ import annotations

import tomllib
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TESTS_CONFIG = _REPO_ROOT / "ty.tests.toml"
_PYPROJECT = _REPO_ROOT / "pyproject.toml"

# 与仓库布局约定的不可枚举目录保持一致（vendor/生成物/运行数据）。
_SKIP_ANY_PART = {"__pycache__", "node_modules", ".venv", ".git"}
_SKIP_TOP_LEVEL = {
    "build",
    "dist",
    "data",
    "artifacts",
    ".cache",
    ".codex",
    ".zcode",
    ".hypothesis",
    ".pytest_cache",
    ".ruff_cache",
    "test-results",
    "logs",
    ".tach",
    ".github",
}


def _on_disk_test_roots() -> set[str]:
    roots = set()
    for path in _REPO_ROOT.rglob("tests"):
        if not path.is_dir():
            continue
        relative = path.relative_to(_REPO_ROOT)
        if relative.parts[0] in _SKIP_TOP_LEVEL or any(
            part in _SKIP_ANY_PART for part in relative.parts
        ):
            continue
        if any(item.suffix == ".py" for item in path.rglob("*.py")):
            roots.add(relative.as_posix())
    return roots


def _load_tests_config() -> dict[str, object]:
    with _TESTS_CONFIG.open("rb") as handle:
        return tomllib.load(handle)


def _tests_include() -> list[str]:
    config = _load_tests_config()
    src = config["src"]
    assert isinstance(src, dict)
    include = src["include"]
    assert isinstance(include, list)
    return [str(entry) for entry in include]


def test_tests_include_matches_on_disk_test_roots_exactly() -> None:
    """include == 磁盘现实：新 tests 目录必须显式登记，删除目录必须同步摘除."""
    assert set(_tests_include()) == _on_disk_test_roots()


def test_tests_include_entries_are_literal_directories() -> None:
    """通配符写法整体禁用（防工具版本间 glob 语义漂移）."""
    for entry in _tests_include():
        assert "*" not in entry, entry
        assert (_REPO_ROOT / entry).is_dir(), entry


def _iter_keys(mapping: dict[str, object]) -> list[str]:
    keys: list[str] = []
    for key, value in mapping.items():
        keys.append(key)
        if isinstance(value, dict):
            keys.extend(_iter_keys(value))
    return keys


def test_tests_gate_runs_without_baseline() -> None:
    """#540 清零后 tests 门不得再挂任何 baseline（防存量债悄悄回潮）."""
    config = _load_tests_config()
    keys = _iter_keys(config)
    assert all("baseline" not in key.lower() for key in keys), (
        f"tests 类型门已清零, 不得重新引入 baseline: {keys}"
    )


def test_prod_include_covers_all_workspace_packages_backend_and_tooling() -> None:
    """全部 workspace 包 src、backend、tooling 与核心 scripts 须在生产门 include 里."""
    with _PYPROJECT.open("rb") as handle:
        pyproject = tomllib.load(handle)
    assert "basedpyright" not in pyproject["tool"]
    ty_cfg = pyproject["tool"]["ty"]
    include = ty_cfg["src"]["include"]
    extra_paths = ty_cfg["environment"]["extra-paths"]

    workspace_members = pyproject["tool"]["uv"]["workspace"]["members"]
    expected_member_srcs = [f"{member}/src" for member in workspace_members]
    expected_extra = [
        "tooling/agent_harness",
        "tooling/contracts",
        "tooling/dev",
        "tooling/quality",
        "tooling/release",
        "scripts/architecture",
        "scripts/type.py",
        "scripts/test.py",
        "scripts/analyze_slow_tests.py",
    ]

    for entry in (*expected_member_srcs, *expected_extra):
        assert entry in include, f"missing from [tool.ty.src].include: {entry}"
        assert (_REPO_ROOT / entry).exists(), (
            f"stale entry in [tool.ty.src].include: {entry}"
        )

    for entry in include:
        assert "*" not in entry, f"生产门 include 应使用字面路径: {entry}"

    for member_src in expected_member_srcs:
        assert member_src in extra_paths, (
            f"missing from [tool.ty.environment].extra-paths: {member_src}"
        )

    pythonpath = pyproject["tool"]["pytest"]["ini_options"]["pythonpath"]
    assert "packages/application/src" in pythonpath


def test_prod_ty_strict_rules_and_ruff_isc_parity() -> None:
    """生产门严禁无用/宽泛 ignore，核心包保持严格覆盖，Ruff 承接 ISC001/ISC002."""
    with _PYPROJECT.open("rb") as handle:
        pyproject = tomllib.load(handle)
    ty_cfg = pyproject["tool"]["ty"]
    rules = ty_cfg["rules"]
    assert rules["unused-ignore-comment"] == "error"
    assert rules["unused-type-ignore-comment"] == "error"
    assert rules["blanket-ignore-comment"] == "error"

    overrides = ty_cfg["overrides"]
    pkg_override = next(
        (item for item in overrides if "packages/*/src/**" in item.get("include", [])),
        None,
    )
    assert pkg_override is not None, "missing packages/*/src/** strict override"
    override_rules = pkg_override["rules"]
    assert override_rules["possibly-unresolved-reference"] == "error"
    assert override_rules["redundant-cast"] == "error"
    assert override_rules["missing-type-argument"] == "error"

    ruff_select = set(pyproject["tool"]["ruff"]["lint"]["select"])
    assert {"ISC001", "ISC002"} <= ruff_select
    assert "ISC" not in ruff_select

    tests_cfg = _load_tests_config()
    tests_rules = tests_cfg["rules"]
    assert isinstance(tests_rules, dict)
    assert tests_rules["unused-ignore-comment"] == "error"
    assert tests_rules["unused-type-ignore-comment"] == "error"
    assert tests_rules["blanket-ignore-comment"] == "error"


def test_retired_pyright_typings_shadow_and_win32_never_return() -> None:
    """已退役的 pyright、陈旧 typings/、影子套件与 win32 锁标记不得回潮."""
    assert not (_REPO_ROOT / "pyright.tests.json").exists()
    assert not (_REPO_ROOT / "typings").exists()
    assert not (_REPO_ROOT / ".github" / "workflows" / "toolchain-shadow.yml").exists()
    assert not (_REPO_ROOT / "tooling" / "quality" / "shadow").exists()

    with _PYPROJECT.open("rb") as handle:
        pyproject = tomllib.load(handle)
    uv_cfg = pyproject["tool"]["uv"]
    for key in ("environments", "required-environments"):
        markers = uv_cfg[key]
        assert any("linux" in m and "x86_64" in m for m in markers)
        assert any("darwin" in m and "arm64" in m for m in markers)
        assert all("win32" not in m for m in markers), f"stale win32 marker in {key}"


def test_guard_self_check_disk_enumeration_is_non_trivial() -> None:
    """守卫自身的枚举必须看见真实规模，防止跳过逻辑误伤成空集."""
    roots = _on_disk_test_roots()
    assert len(roots) >= 18
    assert "packages/data/tests" in roots
    assert "tests" in roots
