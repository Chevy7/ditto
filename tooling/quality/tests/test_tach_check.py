"""Unit tests and Seam 1 synthetic fault probes for `tooling.quality.tach_check`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tooling.quality.tach_check import REPO_ROOT, _to_mod, run_tach_check
from tooling.quality.tach_check import main as tach_check_main

_BASE_TOML = (
    "exact = true\nignore_type_checking_imports = false\n"
    'forbid_circular_dependencies = true\nroot_module = "ignore"\n'
    'source_roots = ["packages/kernel/src","packages/platform/src",'
    '"packages/data/src","packages/strategy/src","apps/backend/src"]\n'
    '[rules]\nunused_ignore_directives = "error"\n'
    'require_ignore_directive_reasons = "error"\n'
    '[[modules]]\npath = "ditto_kernel"\ndepends_on = []\n'
    '[[modules]]\npath = "ditto_platform"\ndepends_on = ["ditto_kernel"]\n'
    '[[modules]]\npath = "ditto_data"\ndepends_on = ["ditto_kernel","ditto_platform"]\n'
    '[[modules]]\npath = "ditto_strategy"\n'
    'depends_on = ["ditto_kernel","ditto_platform"]\n'
    '[[modules]]\npath = "ditto_apps.registry.universe"\ndepends_on = ["ditto_data"]\n'
    '[[modules]]\npath = "ditto_apps.registry"\ndepends_on = []\n'
    '[[modules]]\npath = "ditto_apps"\ndepends_on = ["ditto_apps.registry"]\n'
    '[[interfaces]]\nfrom = [".*"]\n'
    'expose = ["^[A-Za-z][A-Za-z0-9_]*(\\\\.[A-Za-z][A-Za-z0-9_]*)*$"]\n'
)
_K = "packages/kernel/src/ditto_kernel"
_P = "packages/platform/src/ditto_platform"
_S = "packages/strategy/src/ditto_strategy"
_D = "packages/data/src/ditto_data"
_CLEAN: dict[str, str] = {
    f"{_K}/__init__.py": "PUB = 1\n",
    f"{_K}/_secret.py": "SECRET = 42\n",
    f"{_P}/__init__.py": "from ditto_kernel import PUB\n",
    f"{_D}/__init__.py": (
        "from ditto_kernel import PUB\nimport ditto_platform\nDATA = 1\n"
    ),
    f"{_S}/__init__.py": "from ditto_kernel import PUB\nimport ditto_platform\n",
    "apps/backend/src/ditto_apps/__init__.py": "import ditto_apps.registry\n",
    "apps/backend/src/ditto_apps/registry/__init__.py": "REG = 1\n",
    "apps/backend/src/ditto_apps/registry/universe.py": "from ditto_data import DATA\n",
}


def _seed(root: Path, files: dict[str, str], toml: str = _BASE_TOML) -> Path:
    for rel, content in files.items():
        tgt = root / rel
        tgt.parent.mkdir(parents=True, exist_ok=True)
        tgt.write_text(content, encoding="utf-8")
    (root / "tach.toml").write_text(toml, encoding="utf-8")
    return root


def test_real_repository_passes_native_tach_check() -> None:
    res = run_tach_check(REPO_ROOT)
    assert res.exit_code == 0, res.formatted_output
    assert (res.diagnostics, res.unused_dependencies, res.empty_scan) == ((), (), False)


def test_probe_rejects_boundary_private_and_cycle_violations(tmp_path: Path) -> None:
    for name, rel, src, code in (
        ("krev", f"{_K}/b.py", "import ditto_platform\n", "UndeclaredDependency"),
        ("xcap", f"{_S}/b.py", "import ditto_data\n", "UndeclaredDependency"),
        (
            "nreg",
            "apps/backend/src/ditto_apps/r.py",
            "from ditto_data import DATA\n",
            "UndeclaredDependency",
        ),
        (
            "ureg",
            "apps/backend/src/ditto_apps/registry/x.py",
            "import ditto_strategy\n",
            "UndeclaredDependency",
        ),
        (
            "priv",
            f"{_P}/leak.py",
            "from ditto_kernel._secret import SECRET\n",
            "PrivateDependency",
        ),
        (
            "ign",
            f"{_S}/bad.py",
            "# tach-ignore\nimport ditto_data\n",
            "MissingIgnoreDirectiveReason",
        ),
    ):
        res = run_tach_check(_seed(tmp_path / name, {**_CLEAN, rel: src}))
        assert res.exit_code == 1, name
        assert any(d.code == code for d in res.diagnostics), name

    # TYPE_CHECKING inter-module cycle + negative control
    tc = _seed(
        tmp_path / "tc",
        {
            **_CLEAN,
            f"{_K}/c.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n    import ditto_platform\n"
            ),
        },
    )
    strict = run_tach_check(tc)
    assert strict.exit_code == 1
    assert any(
        d.code in {"UndeclaredDependency", "CircularDependency"}
        for d in strict.diagnostics
    )
    (tc / "tach.toml").write_text(
        _BASE_TOML.replace(
            "ignore_type_checking_imports = false",
            "ignore_type_checking_imports = true",
        ),
        "utf-8",
    )
    assert run_tach_check(tc).exit_code == 0

    # Intra-module file cycle (with TYPE_CHECKING)
    fc = run_tach_check(
        _seed(
            tmp_path / "fc",
            {
                **_CLEAN,
                f"{_K}/a.py": "from ditto_kernel import b\n",
                f"{_K}/b.py": (
                    "from typing import TYPE_CHECKING\n"
                    "if TYPE_CHECKING:\n    from ditto_kernel import a\n"
                ),
            },
        )
    )
    assert fc.exit_code == 1
    assert {"ditto_kernel.a", "ditto_kernel.b"} <= set(fc.circular_dependencies)

    # Sibling subpackage cycle + .pyi stub cycle
    for tag, stub_rel, stub_src, imp in (
        ("sib", "sub_b/y.py", "Y = 2\n", "from ditto_kernel.sub_b.y import Y\n"),
        ("pyi", "sub_b/s.pyi", "S: int\n", "from ditto_kernel.sub_b.s import S\n"),
    ):
        res = run_tach_check(
            _seed(
                tmp_path / tag,
                {
                    **_CLEAN,
                    f"{_K}/sub_a/__init__.py": "__all__ = []\n",
                    f"{_K}/sub_a/w.py": "W = 1\n",
                    f"{_K}/sub_a/x.py": imp,
                    f"{_K}/sub_b/__init__.py": "__all__ = []\n",
                    f"{_K}/{stub_rel}": stub_src,
                    f"{_K}/sub_b/z.py": "from ditto_kernel.sub_a.w import W\n",
                },
            )
        )
        assert res.exit_code == 1
        assert {"ditto_kernel.sub_a", "ditto_kernel.sub_b"} <= set(
            res.circular_dependencies
        )
    assert (
        _to_mod("src/pkg/mod.py", ["src", "."]),
        _to_mod("src/pkg/stub.pyi", ["src", "."]),
    ) == ("pkg.mod", "pkg.stub")


def test_probe_exact_unused_interface_config_and_deterministic_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    idle_d = _seed(
        tmp_path / "idle",
        {**_CLEAN, f"{_S}/__init__.py": "from ditto_kernel import PUB\n"},
    )
    idle = run_tach_check(idle_d)
    assert idle.exit_code == 1
    assert ("ditto_strategy", ("ditto_platform",)) in idle.unused_dependencies
    (idle_d / "tach.toml").write_text(
        _BASE_TOML.replace("exact = true", "exact = false"), "utf-8"
    )
    assert run_tach_check(idle_d).exit_code == 0

    for tag, extra_toml, code in (
        (
            "ghost",
            '\n[[modules]]\npath = "ditto_ghost.x"\ndepends_on = []\n',
            "ModuleNotFound",
        ),
        (
            "if0",
            '\n[[interfaces]]\nfrom = ["ditto_kernel.ghost"]\nexpose = [".*"]\n',
            "UnknownInterfaceModule",
        ),
        (
            "if1",
            '\n[[interfaces]]\nfrom = ["ditto_ghost.*"]\nexpose = [".*"]\n',
            "UnknownInterfaceModule",
        ),
        (
            "if2",
            '\n[[interfaces]]\nfrom = ["ditto_kernel"]\n'
            'expose = [".*"]\nvisibility = ["*"]\n',
            "UnknownInterfaceModule",
        ),
        (
            "if3",
            '\n[[interfaces]]\nfrom = ["ditto_kernel"]\n'
            'expose = [".*"]\nvisibility = [".*"]\n',
            "UnknownInterfaceModule",
        ),
    ):
        res = run_tach_check(_seed(tmp_path / tag, _CLEAN, _BASE_TOML + extra_toml))
        assert res.exit_code == 1, tag
        assert any(d.code == code for d in res.diagnostics), tag

    plural = _seed(
        tmp_path / "plural",
        {
            f"{_K}/__init__.py": "PUB = 1\n",
            f"{_P}/__init__.py": "from ditto_kernel import PUB\n",
            f"{_D}/__init__.py": "from ditto_kernel import PUB\n",
        },
        "exact = true\nforbid_circular_dependencies = true\n"
        'source_roots = ["packages/kernel/src","packages/platform/src",'
        '"packages/data/src"]\n'
        '[[modules]]\npath = "ditto_kernel"\ndepends_on = []\n'
        '[[modules]]\npaths = ["ditto_platform","ditto_data"]\n'
        'depends_on = ["ditto_kernel"]\n'
        '[[interfaces]]\nfrom = ["ditto_kernel"]\nexpose = ["^[A-Za-z]+$"]\n'
        'visibility = ["ditto_platform","ditto_data"]\n',
    )
    assert run_tach_check(plural).exit_code == 0

    assert run_tach_check(tmp_path / "missing").diagnostics[0].code == "MissingConfig"
    for bad_sr in ("../outside", "./packages/kernel/src"):
        res = run_tach_check(
            _seed(
                tmp_path / f"sr_{len(bad_sr)}",
                _CLEAN,
                _BASE_TOML.replace('"packages/kernel/src"', f'"{bad_sr}"'),
            )
        )
        assert (res.exit_code, res.diagnostics[0].code) == (1, "InvalidConfig")

    dot = _seed(
        tmp_path / "dot",
        {"mod_a/__init__.py": "import mod_b\n", "mod_b/__init__.py": "X = 1\n"},
        'exact = true\n[[modules]]\npath = "mod_a"\ndepends_on = ["mod_b"]\n'
        '[[modules]]\npath = "mod_b"\ndepends_on = []\n',
    )
    assert run_tach_check(dot).exit_code == 0

    empty = _seed(
        tmp_path / "empty",
        {f"{_K}/__init__.py": "PUB = 1\n"},
        'exact = true\nsource_roots = ["packages/kernel/src"]\n'
        '[[modules]]\npath = "ditto_kernel"\ndepends_on = []\n',
    )
    assert tach_check_main(["--root", str(empty), "--output", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["empty_scan"] is True

    multi = _seed(
        tmp_path / "multi",
        {
            **_CLEAN,
            f"{_K}/bad.py": "import ditto_platform\n",
            f"{_S}/bad.py": "import ditto_data\n",
            f"{_P}/leak.py": "from ditto_kernel._secret import SECRET\n",
        },
    )
    outs = []
    for _ in range(3):
        assert tach_check_main(["--root", str(multi), "--output", "json"]) == 1
        outs.append(capsys.readouterr().out)
    assert len(set(outs)) == 1
