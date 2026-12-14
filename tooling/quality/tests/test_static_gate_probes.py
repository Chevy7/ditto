"""Permanent synthetic fault probes for Python static gates (Astral ty + Ruff ISC)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_VENV_BIN = _REPO_ROOT / ".venv/bin"


def _tool(name: str) -> str:
    if (cand := _VENV_BIN / name).is_file():
        return str(cand)
    res = shutil.which(name)
    assert res is not None, f"missing static-gate binary: {name}"
    return res


def _lit(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ", ".join(_lit(x) for x in v) + "]"
    raise TypeError(f"unsupported TOML probe value: {v!r}")


def _write_probe_pyproject(dst: Path) -> None:
    ty_cfg = tomllib.loads(_PYPROJECT.read_text("utf-8"))["tool"]["ty"]
    lines = [
        "[tool.ty.environment]",
        *(
            f"{k} = {_lit(v)}"
            for k, v in ty_cfg.get("environment", {}).items()
            if k != "extra-paths"
        ),
        "",
        "[tool.ty.rules]",
        *(f"{k} = {_lit(v)}" for k, v in ty_cfg.get("rules", {}).items()),
    ]
    for ov in ty_cfg.get("overrides", []):
        lines += [
            "",
            "[[tool.ty.overrides]]",
            *(f"{k} = {_lit(v)}" for k, v in ov.items() if k != "rules"),
        ]
        if "rules" in ov:
            lines += [
                "",
                "[tool.ty.overrides.rules]",
                *(f"{k} = {_lit(v)}" for k, v in ov["rules"].items()),
            ]
    (dst / "pyproject.toml").write_text("\n".join(lines) + "\n", "utf-8")


_TY_PROBES: tuple[tuple[str, str, str, str], ...] = (
    (
        "protocol_mismatch",
        "apps/backend/src/pm.py",
        "invalid-argument-type",
        "from typing import Protocol\nclass P(Protocol):\n"
        "    def close(self, s: str) -> float: ...\n"
        "class Bad:\n    def close(self, s: int) -> str: return str(s)\n"
        "def f(src: P) -> float: return src.close('000001.SZ')\n_ = f(Bad())\n",
    ),
    (
        "strict_none",
        "packages/probe_pkg/src/sn.py",
        "unsupported-operator",
        "from decimal import Decimal\n"
        "def f(v: Decimal | None) -> Decimal: return v * Decimal('2')\n",
    ),
    (
        "strict_inv",
        "packages/probe_pkg/src/si.py",
        "invalid-argument-type",
        "def f(xs: list[int | float]) -> int:\n    xs.append(1.5)\n"
        "    return len(xs)\nints: list[int] = [1]\n_ = f(ints)\n",
    ),
    (
        "tooling_err",
        "tooling/probe_tool/t.py",
        "invalid-argument-type",
        "def r(a: int, b: int) -> float: return a / b\n_ = r('10', 2)\n",
    ),
    (
        "unused_type_ignore",
        "apps/backend/src/u1.py",
        "unused-type-ignore-comment",
        "x: int = 1  # type: ignore\n",
    ),
    (
        "unused_ty_ignore",
        "apps/backend/src/u2.py",
        "unused-ignore-comment",
        "x: int = 1  # ty: ignore[invalid-assignment]\n",
    ),
    (
        "blanket_ty_ignore",
        "apps/backend/src/u3.py",
        "blanket-ignore-comment",
        "def f(x: int) -> str:\n    return x  # ty: ignore\n",
    ),
    (
        "redundant_cast",
        "packages/probe_pkg/src/rc.py",
        "redundant-cast",
        "from typing import cast\ndef f(x: int) -> int: return cast(int, x)\n",
    ),
    (
        "possibly_unresolved",
        "packages/probe_pkg/src/pu.py",
        "possibly-unresolved-reference",
        "def f(flag: bool) -> int:\n    if flag:\n        val = 1\n    return val\n",
    ),
    (
        "missing_type_arg",
        "packages/probe_pkg/src/mt.py",
        "missing-type-argument",
        "def f(items: list) -> int: return len(items)\n",
    ),
)


@pytest.mark.parametrize(
    ("probe_id", "rel_path", "expected_rule", "source"),
    _TY_PROBES,
    ids=[x[0] for x in _TY_PROBES],
)
def test_ty_catches_synthetic_type_violation(
    tmp_path: Path, probe_id: str, rel_path: str, expected_rule: str, source: str
) -> None:
    _write_probe_pyproject(tmp_path)
    pf = tmp_path / rel_path
    pf.parent.mkdir(parents=True, exist_ok=True)
    pf.write_text(source, "utf-8")
    fl = (
        f"check --project {tmp_path} --error-on-warning "
        f"--python {_REPO_ROOT / '.venv'} --output-format concise"
    )
    cmd = [_tool("ty"), *fl.split(), str(pf)]
    res = subprocess.run(  # noqa: S603 - repo-pinned ty binary
        cmd, check=False, capture_output=True, text=True
    )
    out = f"{res.stdout}\n{res.stderr}"
    assert res.returncode != 0, f"ty missed {probe_id}:\n{out}"
    assert expected_rule in out, f"expected {expected_rule!r} for {probe_id}:\n{out}"


def test_ruff_isc001_and_isc002_catch_implicit_string_concat(tmp_path: Path) -> None:
    ruff = _tool("ruff")
    for name, src, code in (
        ("bad1.py", 'TEXT = "alpha" "beta"\n', "ISC001"),
        ("bad2.py", 'TEXT = "alpha" \\\n    "beta"\n', "ISC002"),
        ("good.py", 'TEXT = (\n    "alpha "\n    "beta"\n)\n', None),
    ):
        f = tmp_path / name
        f.write_text(src, "utf-8")
        res = subprocess.run(  # noqa: S603 - repo-pinned ruff binary
            [ruff, "check", "--config", str(_PYPROJECT), "--no-cache", str(f)],
            check=False,
            capture_output=True,
            text=True,
        )
        if code is None:
            assert res.returncode == 0, res.stdout
        else:
            assert res.returncode != 0, f"ruff missed {code}"
            assert code in res.stdout, res.stdout
