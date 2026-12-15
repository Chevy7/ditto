"""Pin Astral ty type-gate coverage, single-package layout, and lock invariants."""

from __future__ import annotations

import tomllib
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_SKIP_ANY = {"__pycache__", "node_modules", ".venv", ".git"}
_SKIP_TOP_S = (
    "build dist data artifacts .cache .codex .zcode .hypothesis "
    ".pytest_cache .ruff_cache test-results logs .tach .github"
)
_SKIP_TOP = set(_SKIP_TOP_S.split())


def _iter_keys(m: dict[str, object]) -> list[str]:
    return [
        k
        for k, v in m.items()
        for k in (k, *(_iter_keys(v) if isinstance(v, dict) else ()))
    ]


def test_ty_prod_tests_strict_rules_and_retired_artifacts() -> None:
    cfg = tomllib.loads((_REPO / "ty.tests.toml").read_text("utf-8"))
    inc = [str(x) for x in cfg["src"]["include"]]
    roots = {
        p.relative_to(_REPO).as_posix()
        for p in _REPO.rglob("tests")
        if p.is_dir()
        and p.relative_to(_REPO).parts[0] not in _SKIP_TOP
        and not (set(p.relative_to(_REPO).parts) & _SKIP_ANY)
        and any(p.rglob("*.py"))
    }
    assert len(roots) >= 19
    assert {"packages/data/tests", "tooling/ci/tests", "tests"} <= roots
    assert set(inc) == roots
    assert all("*" not in e and (_REPO / e).is_dir() for e in inc)
    assert all("baseline" not in k.lower() for k in _iter_keys(cfg))

    pyp = tomllib.loads((_REPO / "pyproject.toml").read_text("utf-8"))
    tach = tomllib.loads((_REPO / "tach.toml").read_text("utf-8"))
    assert "basedpyright" not in pyp["tool"]
    ty_cfg = pyp["tool"]["ty"]
    pinc, extra_paths = ty_cfg["src"]["include"], ty_cfg["environment"]["extra-paths"]
    src_roots = [str(sr) for sr in tach["source_roots"]]
    assert len(src_roots) == 12
    extra_s = (
        "tooling/agent_harness tooling/ci tooling/contracts tooling/dev "
        "tooling/quality tooling/release scripts/architecture "
        "scripts/type.py scripts/test.py scripts/analyze_slow_tests.py"
    )
    for entry in (*src_roots, *extra_s.split()):
        assert entry in pinc, entry
        assert (_REPO / entry).exists(), entry
    assert all("*" not in e for e in pinc)
    assert set(src_roots) <= set(extra_paths)
    assert (
        "packages/application/src" in pyp["tool"]["pytest"]["ini_options"]["pythonpath"]
    )

    ign_rules = (
        "unused-ignore-comment",
        "unused-type-ignore-comment",
        "blanket-ignore-comment",
    )
    for r in ign_rules:
        assert (cfg["rules"][r], ty_cfg["rules"][r]) == ("error", "error")
    pkg_ov = next(
        (
            ov
            for ov in ty_cfg["overrides"]
            if "packages/*/src/**" in ov.get("include", [])
        ),
        None,
    )
    assert pkg_ov is not None
    for r in (
        "possibly-unresolved-reference",
        "redundant-cast",
        "missing-type-argument",
    ):
        assert pkg_ov["rules"][r] == "error"
    ruff_sel = set(pyp["tool"]["ruff"]["lint"]["select"])
    assert {"ISC001", "ISC002"} <= ruff_sel
    assert "ISC" not in ruff_sel

    for rel in (
        "pyright.tests.json",
        "typings",
        ".github/workflows/toolchain-shadow.yml",
        "tooling/quality/shadow",
    ):
        assert not (_REPO / rel).exists(), rel
    assert "commitizen" not in pyp["tool"]
    uv_cfg = pyp["tool"]["uv"]
    for key in ("environments", "required-environments"):
        ms = uv_cfg[key]
        assert any("linux" in m and "x86_64" in m for m in ms)
        assert any("linux" in m and "aarch64" in m for m in ms)
        assert any("darwin" in m and "arm64" in m for m in ms)
        assert all("win32" not in m for m in ms)
