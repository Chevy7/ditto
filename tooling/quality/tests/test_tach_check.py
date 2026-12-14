"""Unit tests and synthetic violation probes for `tooling.quality.tach_check`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tooling.quality.tach_check import (
    _detect_file_and_sibling_cycles,
    _file_to_dotted_module,
    run_tach_check,
)
from tooling.quality.tach_check import main as tach_check_main


def _seed_workspace(
    root: Path,
    files: dict[str, str],
    tach_toml: str,
    packages: tuple[str, ...] = ("kernel", "platform", "data", "strategy", "apps"),
) -> None:
    """Create a realistic multi-pyproject uv workspace fixture for tach probes."""
    for pkg in packages:
        pkg_dir = root / ("apps/backend" if pkg == "apps" else f"packages/{pkg}")
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "pyproject.toml").write_text(
            f'[project]\nname = "ditto-{pkg}"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (root / "tach.toml").write_text(tach_toml, encoding="utf-8")


_BASE_TOML = """\
exact = true
ignore_type_checking_imports = false
forbid_circular_dependencies = true
root_module = "ignore"

source_roots = [
  "packages/kernel/src",
  "packages/platform/src",
  "packages/data/src",
  "packages/strategy/src",
  "apps/backend/src",
]

[rules]
unused_ignore_directives = "error"
require_ignore_directive_reasons = "error"

[[modules]]
path = "ditto_kernel"
depends_on = []

[[modules]]
path = "ditto_platform"
depends_on = ["ditto_kernel"]

[[modules]]
path = "ditto_data"
depends_on = ["ditto_kernel", "ditto_platform"]

[[modules]]
path = "ditto_strategy"
depends_on = ["ditto_kernel", "ditto_platform"]

[[modules]]
path = "ditto_apps.registry.universe"
depends_on = ["ditto_data"]

[[modules]]
path = "ditto_apps.registry"
depends_on = []

[[modules]]
path = "ditto_apps"
depends_on = ["ditto_apps.registry"]

[[interfaces]]
from = [".*"]
expose = ["^[A-Za-z][A-Za-z0-9_]*(\\\\.[A-Za-z][A-Za-z0-9_]*)*$"]
"""

_CLEAN_FILES = {
    "packages/kernel/src/ditto_kernel/__init__.py": "PUB = 1\n",
    "packages/kernel/src/ditto_kernel/_secret.py": "SECRET = 42\n",
    "packages/platform/src/ditto_platform/__init__.py": (
        "from ditto_kernel import PUB\n"
    ),
    "packages/data/src/ditto_data/__init__.py": (
        "from ditto_kernel import PUB\nimport ditto_platform\nDATA = 1\n"
    ),
    "packages/strategy/src/ditto_strategy/__init__.py": (
        "from ditto_kernel import PUB\nimport ditto_platform\n"
    ),
    "apps/backend/src/ditto_apps/__init__.py": "import ditto_apps.registry\n",
    "apps/backend/src/ditto_apps/registry/__init__.py": "REG = 1\n",
    "apps/backend/src/ditto_apps/registry/universe.py": "from ditto_data import DATA\n",
}


def test_probe_rejects_kernel_reverse_and_cross_capability_imports(
    tmp_path: Path,
) -> None:
    kernel_dir = tmp_path / "kernel_rev"
    _seed_workspace(
        kernel_dir,
        {
            **_CLEAN_FILES,
            "packages/kernel/src/ditto_kernel/bad.py": "import ditto_platform\n",
        },
        _BASE_TOML,
    )
    res_kernel = run_tach_check(kernel_dir)
    assert res_kernel.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in res_kernel.diagnostics)

    cap_dir = tmp_path / "cross_cap"
    _seed_workspace(
        cap_dir,
        {
            **_CLEAN_FILES,
            "packages/strategy/src/ditto_strategy/bad.py": "import ditto_data\n",
        },
        _BASE_TOML,
    )
    res_cap = run_tach_check(cap_dir)
    assert res_cap.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in res_cap.diagnostics)


def test_probe_rejects_type_checking_hidden_cycle_with_negative_control(
    tmp_path: Path,
) -> None:
    """Inter-module cycle hidden behind ``if TYPE_CHECKING:`` is rejected."""
    _seed_workspace(
        tmp_path,
        {
            **_CLEAN_FILES,
            "packages/kernel/src/ditto_kernel/cycle.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    import ditto_platform\n"
            ),
        },
        _BASE_TOML,
    )
    strict = run_tach_check(tmp_path)
    assert strict.exit_code == 1
    assert any(
        d.code in {"UndeclaredDependency", "CircularDependency"}
        for d in strict.diagnostics
    )

    relaxed_toml = _BASE_TOML.replace(
        "ignore_type_checking_imports = false",
        "ignore_type_checking_imports = true",
    )
    (tmp_path / "tach.toml").write_text(relaxed_toml, encoding="utf-8")
    relaxed = run_tach_check(tmp_path)
    assert relaxed.exit_code == 0


def test_probe_rejects_intra_module_file_sibling_and_type_checking_cycles(
    tmp_path: Path,
) -> None:
    """Cycles inside a single declared ``[[modules]]`` bucket are caught via SCC."""
    # 1. Mutual file import inside ditto_kernel (including TYPE_CHECKING)
    file_cycle_dir = tmp_path / "file_cycle"
    _seed_workspace(
        file_cycle_dir,
        {
            **_CLEAN_FILES,
            "packages/kernel/src/ditto_kernel/alpha.py": (
                "from ditto_kernel import beta\n"
            ),
            "packages/kernel/src/ditto_kernel/beta.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from ditto_kernel import alpha\n"
            ),
        },
        _BASE_TOML,
    )
    file_res = run_tach_check(file_cycle_dir)
    assert file_res.exit_code == 1
    assert {"ditto_kernel.alpha", "ditto_kernel.beta"} <= set(
        file_res.circular_dependencies
    )

    # 2. Sibling subpackage cycle without any file-to-file cycle:
    #    sub_a/x.py -> sub_b/y.py and sub_b/z.py -> sub_a/w.py
    sib_cycle_dir = tmp_path / "sibling_cycle"
    _seed_workspace(
        sib_cycle_dir,
        {
            **_CLEAN_FILES,
            "packages/kernel/src/ditto_kernel/sub_a/__init__.py": "__all__ = []\n",
            "packages/kernel/src/ditto_kernel/sub_a/w.py": "W = 1\n",
            "packages/kernel/src/ditto_kernel/sub_a/x.py": (
                "from ditto_kernel.sub_b.y import Y\n"
            ),
            "packages/kernel/src/ditto_kernel/sub_b/__init__.py": "__all__ = []\n",
            "packages/kernel/src/ditto_kernel/sub_b/y.py": "Y = 2\n",
            "packages/kernel/src/ditto_kernel/sub_b/z.py": (
                "from ditto_kernel.sub_a.w import W\n"
            ),
        },
        _BASE_TOML,
    )
    sib_res = run_tach_check(sib_cycle_dir)
    assert sib_res.exit_code == 1
    assert {"ditto_kernel.sub_a", "ditto_kernel.sub_b"} <= set(
        sib_res.circular_dependencies
    )


def test_probe_rejects_apps_non_registry_unowned_registry_and_private_bypass(
    tmp_path: Path,
) -> None:
    non_reg = tmp_path / "non_reg"
    _seed_workspace(
        non_reg,
        {
            **_CLEAN_FILES,
            "apps/backend/src/ditto_apps/api_route.py": "from ditto_data import DATA\n",
        },
        _BASE_TOML,
    )
    res_nr = run_tach_check(non_reg)
    assert res_nr.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in res_nr.diagnostics)

    unowned_reg = tmp_path / "unowned_reg"
    _seed_workspace(
        unowned_reg,
        {
            **_CLEAN_FILES,
            "apps/backend/src/ditto_apps/registry/future.py": "import ditto_strategy\n",
        },
        _BASE_TOML,
    )
    res_ur = run_tach_check(unowned_reg)
    assert res_ur.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in res_ur.diagnostics)

    priv = tmp_path / "private_bypass"
    _seed_workspace(
        priv,
        {
            **_CLEAN_FILES,
            "packages/platform/src/ditto_platform/leak.py": (
                "from ditto_kernel._secret import SECRET\n"
            ),
        },
        _BASE_TOML,
    )
    res_priv = run_tach_check(priv)
    assert res_priv.exit_code == 1
    assert any(d.code == "PrivateDependency" for d in res_priv.diagnostics)


def test_probe_rejects_exact_idle_dep_honors_exact_false_and_rejects_unreasoned_ignore(
    tmp_path: Path,
) -> None:
    idle_dir = tmp_path / "idle"
    _seed_workspace(
        idle_dir,
        {
            **_CLEAN_FILES,
            "packages/strategy/src/ditto_strategy/__init__.py": (
                "from ditto_kernel import PUB\n"
            ),
        },
        _BASE_TOML,
    )
    idle_res = run_tach_check(idle_dir)
    assert idle_res.exit_code == 1
    assert ("ditto_strategy", ("ditto_platform",)) in idle_res.unused_dependencies

    # Explicit exact=False override must disable unused-dependency check
    relaxed_res = run_tach_check(idle_dir, exact=False)
    assert relaxed_res.exit_code == 0
    assert relaxed_res.unused_dependencies == ()

    ignore_dir = tmp_path / "ignore_no_reason"
    _seed_workspace(
        ignore_dir,
        {
            **_CLEAN_FILES,
            "packages/strategy/src/ditto_strategy/bad.py": (
                "# tach-ignore\nimport ditto_data\n"
            ),
        },
        _BASE_TOML,
    )
    ignore_res = run_tach_check(ignore_dir)
    assert ignore_res.exit_code == 1
    assert any(d.code == "MissingIgnoreDirectiveReason" for d in ignore_res.diagnostics)


def test_probe_fails_closed_on_missing_module_and_unknown_interface_module(
    tmp_path: Path,
) -> None:
    # Nonexistent [[modules]] with depends_on = [] must fail closed (ModuleNotFound)
    ghost_dir = tmp_path / "ghost_module"
    ghost_toml = (
        _BASE_TOML + '\n[[modules]]\npath = "ditto_ghost.missing"\ndepends_on = []\n'
    )
    _seed_workspace(ghost_dir, _CLEAN_FILES, ghost_toml)
    ghost_res = run_tach_check(ghost_dir)
    assert ghost_res.exit_code == 1
    assert any(d.code == "ModuleNotFound" for d in ghost_res.diagnostics)

    # Dead module path in [[interfaces]] must fail closed (UnknownInterfaceModule)
    iface_dir = tmp_path / "dead_iface"
    dead_iface_toml = (
        _BASE_TOML
        + '\n[[interfaces]]\nfrom = ["ditto_kernel", "ditto_kernel.ghost"]\n'
        + 'expose = [".*"]\nvisibility = ["ditto_kernel"]\n'
    )
    _seed_workspace(iface_dir, _CLEAN_FILES, dead_iface_toml)
    iface_res = run_tach_check(iface_dir)
    assert iface_res.exit_code == 1
    assert any(d.code == "UnknownInterfaceModule" for d in iface_res.diagnostics)


def test_staging_handles_dot_root_duplicates_and_rejects_path_escape(
    tmp_path: Path,
) -> None:
    # 1. Omitted source_roots defaults to ["."] without recursing into .tach/
    dot_dir = tmp_path / "dot_root"
    (dot_dir / "mod_a").mkdir(parents=True)
    (dot_dir / "mod_a/__init__.py").write_text("import mod_b\n", encoding="utf-8")
    (dot_dir / "mod_b").mkdir(parents=True)
    (dot_dir / "mod_b/__init__.py").write_text("X = 1\n", encoding="utf-8")
    (dot_dir / "tach.toml").write_text(
        "exact = true\nforbid_circular_dependencies = true\n"
        '[[modules]]\npath = "mod_a"\ndepends_on = ["mod_b"]\n'
        '[[modules]]\npath = "mod_b"\ndepends_on = []\n',
        encoding="utf-8",
    )
    assert run_tach_check(dot_dir).exit_code == 0

    # 2. Duplicate source_roots do not crash with SameFileError
    dup_dir = tmp_path / "dup_roots"
    dup_toml = _BASE_TOML.replace(
        '"packages/kernel/src",',
        '"packages/kernel/src",\n  "packages/kernel/src",',
    )
    _seed_workspace(dup_dir, _CLEAN_FILES, dup_toml)
    assert run_tach_check(dup_dir).exit_code == 0

    # 3. Path traversal in source_roots fails closed with ValueError
    esc_dir = tmp_path / "escape_root"
    esc_toml = _BASE_TOML.replace('"packages/kernel/src"', '"../outside"')
    _seed_workspace(esc_dir, _CLEAN_FILES, esc_toml)
    with pytest.raises(ValueError, match="repo-relative"):
        run_tach_check(esc_dir)


def test_empty_scan_fails_closed_and_json_output_is_deterministic(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Empty scan (0 first-party imports) fails closed via CLI --output json
    empty_dir = tmp_path / "empty_scan"
    _seed_workspace(
        empty_dir,
        {"packages/kernel/src/ditto_kernel/__init__.py": "PUB = 1\n"},
        'exact = true\nsource_roots = ["packages/kernel/src"]\n'
        '[[modules]]\npath = "ditto_kernel"\ndepends_on = []\n',
        packages=("kernel",),
    )
    rc = tach_check_main(["--root", str(empty_dir), "--output", "json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["empty_scan"] is True
    assert payload["exit_code"] == 1

    # Multi-violation JSON output is byte-identical across repeated runs
    multi_dir = tmp_path / "multi_err"
    _seed_workspace(
        multi_dir,
        {
            **_CLEAN_FILES,
            "packages/kernel/src/ditto_kernel/bad.py": "import ditto_platform\n",
            "packages/strategy/src/ditto_strategy/bad.py": "import ditto_data\n",
            "packages/platform/src/ditto_platform/leak.py": (
                "from ditto_kernel._secret import SECRET\n"
            ),
        },
        _BASE_TOML,
    )
    outputs = []
    for _ in range(3):
        assert tach_check_main(["--root", str(multi_dir), "--output", "json"]) == 1
        outputs.append(capsys.readouterr().out)
    assert len(set(outputs)) == 1


def test_pyi_stub_sibling_cycle_and_longest_prefix_source_roots(
    tmp_path: Path,
) -> None:
    # 1. .pyi stub edge participates in sibling-subpackage cycle detection
    stub_dir = tmp_path / "pyi_cycle"
    _seed_workspace(
        stub_dir,
        {
            **_CLEAN_FILES,
            "packages/kernel/src/ditto_kernel/sub_a/__init__.py": "__all__ = []\n",
            "packages/kernel/src/ditto_kernel/sub_a/w.py": "W = 1\n",
            "packages/kernel/src/ditto_kernel/sub_a/x.py": (
                "from ditto_kernel.sub_b.stub import S\n"
            ),
            "packages/kernel/src/ditto_kernel/sub_b/__init__.py": "__all__ = []\n",
            "packages/kernel/src/ditto_kernel/sub_b/stub.pyi": "S: int\n",
            "packages/kernel/src/ditto_kernel/sub_b/y.py": (
                "from ditto_kernel.sub_a.w import W\n"
            ),
        },
        _BASE_TOML,
    )
    stub_res = run_tach_check(stub_dir)
    assert stub_res.exit_code == 1
    assert {"ditto_kernel.sub_a", "ditto_kernel.sub_b"} <= set(
        stub_res.circular_dependencies
    )

    # 2. Longest source_root prefix wins over "." regardless of config order
    assert _file_to_dotted_module("src/pkg/mod.py", [".", "src"]) == "pkg.mod"
    assert _file_to_dotted_module("src/pkg/stub.pyi", [".", "src"]) == "pkg.stub"
    acyclic = _detect_file_and_sibling_cycles(
        {
            "packages/a/src/pkg_a/high.py": ["packages/b/src/pkg_b/__init__.py"],
            "packages/b/src/pkg_b/__init__.py": ["packages/a/src/pkg_a/low.py"],
        },
        [".", "packages/a/src", "packages/b/src"],
    )
    assert acyclic == []


def test_interface_validation_rejects_visibility_wildcards_dead_regex_and_accepts_paths(
    tmp_path: Path,
) -> None:
    # visibility wildcards ("*" / ".*") do not match any module in tach 0.35.3
    for bad_vis in ('"*"', '".*"'):
        vis_dir = tmp_path / f"bad_vis_{len(bad_vis)}"
        toml = (
            _BASE_TOML
            + '\n[[interfaces]]\nfrom = ["ditto_kernel"]\n'
            + f'expose = [".*"]\nvisibility = [{bad_vis}]\n'
        )
        _seed_workspace(vis_dir, _CLEAN_FILES, toml)
        res = run_tach_check(vis_dir)
        assert res.exit_code == 1
        assert any(d.code == "UnknownInterfaceModule" for d in res.diagnostics)

    # Dead regex in `from` matching zero declared modules fails closed
    regex_dir = tmp_path / "dead_regex"
    regex_toml = (
        _BASE_TOML + '\n[[interfaces]]\nfrom = ["ditto_ghost.*"]\nexpose = [".*"]\n'
    )
    _seed_workspace(regex_dir, _CLEAN_FILES, regex_toml)
    regex_res = run_tach_check(regex_dir)
    assert regex_res.exit_code == 1
    assert any(d.code == "UnknownInterfaceModule" for d in regex_res.diagnostics)

    # Plural `[[modules]] paths = [...]` is accepted cleanly
    plural_dir = tmp_path / "plural_paths"
    _seed_workspace(
        plural_dir,
        {
            "packages/kernel/src/ditto_kernel/__init__.py": "PUB = 1\n",
            "packages/platform/src/ditto_platform/__init__.py": (
                "from ditto_kernel import PUB\n"
            ),
            "packages/data/src/ditto_data/__init__.py": (
                "from ditto_kernel import PUB\n"
            ),
        },
        "\n".join(
            [
                "exact = true",
                "forbid_circular_dependencies = true",
                "source_roots = [",
                '  "packages/kernel/src",',
                '  "packages/platform/src",',
                '  "packages/data/src",',
                "]",
                "",
                "[[modules]]",
                'path = "ditto_kernel"',
                "depends_on = []",
                "",
                "[[modules]]",
                'paths = ["ditto_platform", "ditto_data"]',
                'depends_on = ["ditto_kernel"]',
                "",
                "[[interfaces]]",
                'from = ["ditto_kernel"]',
                'expose = ["^[A-Za-z][A-Za-z0-9_]*$"]',
                'visibility = ["ditto_platform", "ditto_data"]',
                "",
            ]
        ),
        packages=("kernel", "platform", "data"),
    )
    assert run_tach_check(plural_dir).exit_code == 0

    # Leading "./" in source_roots is rejected fail-closed
    dot_slash_dir = tmp_path / "dot_slash"
    dot_slash_toml = _BASE_TOML.replace(
        '"packages/kernel/src"', '"./packages/kernel/src"'
    )
    _seed_workspace(dot_slash_dir, _CLEAN_FILES, dot_slash_toml)
    with pytest.raises(ValueError, match="silently skipped"):
        run_tach_check(dot_slash_dir)
