"""Seam 4 permanent synthetic fault probes for Python static gates (ty + Ruff ISC).

Replaces the temporary Phase 5A shadow suite with fast, permanent regression
probes verifying that Astral ``ty`` (including real ``[[tool.ty.overrides]]``
glob matching on ``packages/*/src/**``) and Ruff ``ISC001``/``ISC002`` continue
to catch every required fault class without silent degradation.

Complementary Seam 4 probes live in:
- ``tooling/quality/tests/test_tach_check.py`` (Python architecture boundaries)
- ``apps/web/scripts/tsconfig-project-coverage.test.ts`` (TS 7.0 ``tsgo`` probes)
- ``apps/web/scripts/dependency-cruiser-boundary.test.mjs`` (SWC boundary probes)
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_VENV_BIN = _REPO_ROOT / ".venv" / "bin"


def _tool_bin(name: str) -> str:
    candidate = _VENV_BIN / name
    if candidate.is_file():
        return str(candidate)
    resolved = shutil.which(name)
    assert resolved is not None, f"required static-gate binary not found: {name}"
    return resolved


def _toml_literal(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_literal(item) for item in value) + "]"
    msg = f"Unsupported TOML probe value: {value!r}"
    raise TypeError(msg)


def _write_probe_pyproject(project_dir: Path) -> None:
    """Copy repo [tool.ty] verbatim (env, rules, overrides) into an isolated project."""
    with _PYPROJECT.open("rb") as handle:
        pyproject = tomllib.load(handle)
    ty_cfg = dict(pyproject["tool"]["ty"])
    lines: list[str] = ["[tool.ty.environment]"]
    for key, value in ty_cfg.get("environment", {}).items():
        if key != "extra-paths":
            lines.append(f"{key} = {_toml_literal(value)}")
    lines.append("")
    lines.append("[tool.ty.rules]")
    for key, value in ty_cfg.get("rules", {}).items():
        lines.append(f"{key} = {_toml_literal(value)}")
    for override in ty_cfg.get("overrides", []):
        lines.append("")
        lines.append("[[tool.ty.overrides]]")
        for key, value in override.items():
            if key != "rules":
                lines.append(f"{key} = {_toml_literal(value)}")
        if "rules" in override:
            lines.append("")
            lines.append("[tool.ty.overrides.rules]")
            for r_key, r_value in override["rules"].items():
                lines.append(f"{r_key} = {_toml_literal(r_value)}")
    lines.append("")
    (project_dir / "pyproject.toml").write_text("\n".join(lines), encoding="utf-8")


# (probe_id, rel_path_in_probe_project, expected_rule, source)
_TY_PROBES: tuple[tuple[str, str, str, str], ...] = (
    (
        "protocol_mismatch",
        "apps/backend/src/protocol_mismatch.py",
        "invalid-argument-type",
        "\n".join(
            [
                "from typing import Protocol",
                "",
                "class PriceSource(Protocol):",
                "    def close(self, symbol: str) -> float: ...",
                "",
                "class BadSource:",
                "    def close(self, symbol: int) -> str:",
                "        return str(symbol)",
                "",
                "def read_price(src: PriceSource) -> float:",
                "    return src.close('000001.SZ')",
                "",
                "_ = read_price(BadSource())",
                "",
            ]
        ),
    ),
    (
        "strict_none_narrowing",
        "packages/probe_pkg/src/strict_none_narrowing.py",
        "unsupported-operator",
        "\n".join(
            [
                "from decimal import Decimal",
                "",
                "def double_amount(value: Decimal | None) -> Decimal:",
                "    return value * Decimal('2')",
                "",
            ]
        ),
    ),
    (
        "strict_generic_invariance",
        "packages/probe_pkg/src/strict_generic_invariance.py",
        "invalid-argument-type",
        "\n".join(
            [
                "def append_float(items: list[int | float]) -> int:",
                "    items.append(1.5)",
                "    return len(items)",
                "",
                "ints: list[int] = [1, 2]",
                "_ = append_float(ints)",
                "",
            ]
        ),
    ),
    (
        "tooling_type_error",
        "tooling/probe_tool/tooling_type_error.py",
        "invalid-argument-type",
        "\n".join(
            [
                "def format_ratio(numerator: int, denominator: int) -> float:",
                "    return numerator / denominator",
                "",
                "_ = format_ratio('10', 2)",
                "",
            ]
        ),
    ),
    (
        "unused_type_ignore",
        "apps/backend/src/unused_type_ignore.py",
        "unused-type-ignore-comment",
        "x: int = 1  # type: ignore\n",
    ),
    (
        "unused_ty_ignore",
        "apps/backend/src/unused_ty_ignore.py",
        "unused-ignore-comment",
        "x: int = 1  # ty: ignore[invalid-assignment]\n",
    ),
    (
        "blanket_ty_ignore",
        "apps/backend/src/blanket_ty_ignore.py",
        "blanket-ignore-comment",
        "def f(x: int) -> str:\n    return x  # ty: ignore\n",
    ),
    (
        "packages_strict_redundant_cast",
        "packages/probe_pkg/src/packages_strict_redundant_cast.py",
        "redundant-cast",
        "from typing import cast\ndef f(x: int) -> int:\n    return cast(int, x)\n",
    ),
    (
        "packages_strict_possibly_unresolved",
        "packages/probe_pkg/src/packages_strict_possibly_unresolved.py",
        "possibly-unresolved-reference",
        "def f(flag: bool) -> int:\n    if flag:\n        val = 1\n    return val\n",
    ),
    (
        "packages_strict_missing_type_argument",
        "packages/probe_pkg/src/packages_strict_missing_type_argument.py",
        "missing-type-argument",
        "def f(items: list) -> int:\n    return len(items)\n",
    ),
)


@pytest.mark.parametrize(
    ("probe_id", "rel_path", "expected_rule", "source"),
    _TY_PROBES,
    ids=[item[0] for item in _TY_PROBES],
)
def test_ty_catches_synthetic_type_violation(
    tmp_path: Path,
    probe_id: str,
    rel_path: str,
    expected_rule: str,
    source: str,
) -> None:
    """Astral ty must reject each fault under verbatim repo pyproject rules."""
    _write_probe_pyproject(tmp_path)
    probe_file = tmp_path / rel_path
    probe_file.parent.mkdir(parents=True, exist_ok=True)
    probe_file.write_text(source, encoding="utf-8")

    result = subprocess.run(  # noqa: S603 -- repo-pinned ty binary
        [
            _tool_bin("ty"),
            "check",
            "--project",
            str(tmp_path),
            "--error-on-warning",
            "--python",
            str(_REPO_ROOT / ".venv"),
            "--output-format",
            "concise",
            str(probe_file),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    combined = f"{result.stdout}\n{result.stderr}"
    assert result.returncode != 0, f"ty failed to catch {probe_id}:\n{combined}"
    assert expected_rule in combined, (
        f"expected rule {expected_rule!r} for {probe_id}, got:\n{combined}"
    )


def test_ruff_isc001_and_isc002_catch_implicit_string_concat(tmp_path: Path) -> None:
    """Ruff ISC001/ISC002 catch implicit string concat under repo pyproject.toml."""
    bad_single_line = tmp_path / "bad_isc001.py"
    bad_single_line.write_text('TEXT = "alpha" "beta"\n', encoding="utf-8")

    bad_multi_line = tmp_path / "bad_isc002.py"
    bad_multi_line.write_text(
        'TEXT = "alpha" \\\n    "beta"\n',
        encoding="utf-8",
    )

    good_parenthesized = tmp_path / "good_multiline.py"
    good_parenthesized.write_text(
        'TEXT = (\n    "alpha "\n    "beta"\n)\n',
        encoding="utf-8",
    )

    ruff = _tool_bin("ruff")
    for probe, expected_code in (
        (bad_single_line, "ISC001"),
        (bad_multi_line, "ISC002"),
    ):
        res = subprocess.run(  # noqa: S603 -- repo-pinned ruff binary
            [
                ruff,
                "check",
                "--config",
                str(_PYPROJECT),
                "--no-cache",
                str(probe),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0, f"ruff missed {expected_code}: {res.stdout}"
        assert expected_code in res.stdout, res.stdout

    ok_res = subprocess.run(  # noqa: S603 -- repo-pinned ruff binary
        [
            ruff,
            "check",
            "--config",
            str(_PYPROJECT),
            "--no-cache",
            str(good_parenthesized),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert ok_res.returncode == 0, ok_res.stdout
