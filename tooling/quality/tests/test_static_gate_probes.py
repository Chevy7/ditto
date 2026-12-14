"""Seam 4 permanent synthetic fault probes for Python static gates (ty + Ruff ISC).

Replaces the temporary Phase 5A shadow suite with fast, permanent regression
probes verifying that Astral ``ty`` and Ruff ``ISC001``/``ISC002`` continue to
catch every required fault class without silent degradation.

Complementary Seam 4 probes live in:
- ``tooling/quality/tests/test_tach_check.py`` (Python architecture boundaries)
- ``apps/web/scripts/tsconfig-project-coverage.test.ts`` (TS 7.0 ``tsgo`` probes)
- ``apps/web/scripts/dependency-cruiser-boundary.test.mjs`` (SWC boundary probes)
"""

from __future__ import annotations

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


def _repo_strict_ty_toml() -> str:
    """Build a standalone ty.toml mirroring pyproject.toml strict production rules."""
    with _PYPROJECT.open("rb") as handle:
        pyproject = tomllib.load(handle)
    ty_cfg = pyproject["tool"]["ty"]
    rules: dict[str, str] = dict(ty_cfg.get("rules", {}))
    for override in ty_cfg.get("overrides", []):
        if "packages/*/src/**" in override.get("include", []):
            rules.update(override.get("rules", {}))
    lines = [
        "[environment]",
        'python-version = "3.13"',
        'python-platform = "all"',
        "",
        "[rules]",
    ]
    for key, value in sorted(rules.items()):
        lines.append(f'{key} = "{value}"')
    lines.append("")
    return "\n".join(lines)


_TY_PROBES: tuple[tuple[str, str, str], ...] = (
    (
        "protocol_mismatch",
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
        "unused-type-ignore-comment",
        "x: int = 1  # type: ignore\n",
    ),
    (
        "blanket_ty_ignore",
        "blanket-ignore-comment",
        "def f(x: int) -> str:\n    return x  # ty: ignore\n",
    ),
    (
        "packages_strict_redundant_cast",
        "redundant-cast",
        "from typing import cast\ndef f(x: int) -> int:\n    return cast(int, x)\n",
    ),
    (
        "packages_strict_possibly_unresolved",
        "possibly-unresolved-reference",
        "def f(flag: bool) -> int:\n    if flag:\n        val = 1\n    return val\n",
    ),
)


@pytest.mark.parametrize(
    ("probe_id", "expected_rule", "source"),
    _TY_PROBES,
    ids=[item[0] for item in _TY_PROBES],
)
def test_ty_catches_synthetic_type_violation(
    tmp_path: Path,
    probe_id: str,
    expected_rule: str,
    source: str,
) -> None:
    """Astral ty must reject each synthetic fault class under repository rules."""
    cfg_path = tmp_path / "ty.toml"
    cfg_path.write_text(_repo_strict_ty_toml(), encoding="utf-8")
    probe_file = tmp_path / f"{probe_id}.py"
    probe_file.write_text(source, encoding="utf-8")

    result = subprocess.run(  # noqa: S603 -- repo-pinned ty binary
        [
            _tool_bin("ty"),
            "check",
            "--config-file",
            str(cfg_path),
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
